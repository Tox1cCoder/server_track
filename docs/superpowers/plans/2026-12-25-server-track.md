# Server Track Implementation Plan

**Goal:** Web app theo dõi ổ scan `SCAN_HOST` kiểu git, giữ bản sao riêng của mọi phiên bản.

**Architecture:** Một process Python. Worker nền quét SMB và ghi vào SQLite + kho file theo SHA-256;
FastAPI đọc cùng kho đó để hiển thị. Thông báo SMB chỉ đánh thức worker.

**Tech Stack:** Python 3.13, FastAPI, Jinja2, SQLite, `pysmb` (liệt kê share, đọc file),
`smbprotocol` (thông báo thay đổi), Docker Compose.

**Spec:** `docs/superpowers/specs/2026-12-25-server-track-design.md`

**Execution:** làm trực tiếp trong một phiên, mỗi task một commit.

## Global Constraints

- Không có thao tác ghi nào lên ổ scan.
- Theo dõi mọi share dạng disk, tự phát hiện, trừ share ẩn kết thúc bằng `$`.
- Bỏ qua `Thumbs.db`, `desktop.ini`, `~$*`.
- Quét bù 60 giây; dừng lưu khi ổ server còn dưới 20 GB; port 8160.
- Mật khẩu chỉ nằm trong `.env` trên server.

## Review Focus

- Share hoặc folder không đọc được: không ghi là đã xóa.
- File đang scan dở: chưa lưu cho tới khi đứng yên.
- Tạo lại file ở đường dẫn đã xóa: nối tiếp lịch sử cũ.
- Tên file tiếng Việt/Nhật, có `%`, `_`, `#`: duyệt và tải đúng.
- Chỉ đổi thời gian sửa, nội dung giữ nguyên: không tạo phiên bản.

## Tasks

- [x] **1. Kho dữ liệu** `server_track/store.py`, `tests/test_store.py`: bảng `files`, `versions`,
  `events`, `folders`, `baseline`, `meta`; kho blob theo SHA-256.
- [x] **2. Nguồn SMB và bộ so sánh** `source.py`, `tracker.py`, `tests/test_tracker.py`:
  `Tracker.scan() -> ScanResult`. Thay đổi và xóa đều phải thấy ở hai lần quét liên tiếp.
- [x] **3. Worker** `config.py`, `worker.py`, `tests/test_worker.py`: lịch quét, nghe thông báo SMB,
  ghi trạng thái, chờ lâu hơn khi sai mật khẩu để tránh khóa tài khoản.
- [x] **4. Web** `auth.py`, `web.py`, templates, `tests/test_web.py`: đăng nhập, timeline, duyệt,
  lịch sử, xem/tải, trạng thái.
- [ ] **5. Deploy** `Dockerfile`, `compose.yaml`, `README.md`: thử với Samba tạm, rồi chạy thật.
