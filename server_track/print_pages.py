"""The page with print and copy jobs. It requires a login."""
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel

from server_track.dayview import day_values, link_to
from server_track.jobs import JobFilter, JobLog, Total
from server_track.render import Clock, Pages
from server_track.store import Store
from server_track.week import ONE_DAY

JOB_KINDS = {"print": "In", "copy": "Copy"}


class PrintQuery(BaseModel):
    machine: str = ""
    kind: str = ""
    day: str = ""
    page: int = 1


def print_values(jobs: JobLog, clock: Clock, query: PrintQuery) -> dict[str, Any]:
    page = min(max(query.page, 1), 1_000_000)
    kind = query.kind if query.kind in JOB_KINDS else ""

    def on(d: date, kind: str = "") -> JobFilter:
        return JobFilter(
            query.machine, kind, clock.day_start(d), clock.day_start(d + ONE_DAY), page)

    def count(d: date) -> int:
        return sum(t.jobs for t in jobs.totals(on(d, kind)).values())

    values = day_values(clock, jobs.period(JobFilter())[0], query.day, count)
    day = values["day"]
    rows, more = jobs.jobs(on(day, kind))
    totals = jobs.totals(on(day))
    earlier = None if rows else jobs.period(
        JobFilter(query.machine, kind, until=clock.day_start(day)))[1]
    return values | {
        "jobs": rows, "more": more, "page": page, "totals": totals, "kinds": JOB_KINDS,
        "pages": sum(t.pages for k, t in totals.items() if kind in ("", k)),
        "shown": totals.get(kind, Total()).jobs if kind else sum(t.jobs for t in totals.values()),
        "machines": jobs.machines(), "link": link_to("/prints"),
        "f": {"machine": query.machine, "kind": kind, "day": values["day_link"]},
        "earlier": clock.at(earlier).date() if earlier else None,
    }


def print_router(store: Store, jobs: JobLog, pages: Pages, clock: Clock) -> APIRouter:
    router = APIRouter()

    @router.get("/prints")
    def prints(request: Request, query: Annotated[PrintQuery, Query()]) -> Response:
        return pages.page(
            request, "prints.html", "prints", meta=store.meta(),
            **print_values(jobs, clock, query))

    return router
