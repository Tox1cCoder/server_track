# Server Track

Web app theo dõi ổ scan LAN theo kiểu git: file thêm, sửa, xóa, đổi tên; lịch sử từng file;
mở lại bản cũ và file đã xóa. App giữ bản sao riêng và chỉ đọc ổ scan.

## Chạy

```bash
cp .env.example .env    # điền tài khoản SMB, SECRET_KEY, WEB_PASSWORD_HASH
docker compose up -d --build
```

Mở `http://<ip-server>:8170`.

Tạo `WEB_PASSWORD_HASH`:

```bash
docker compose build
docker run --rm -it server-track:latest python -m server_track.auth
```

Đổi mật khẩu: sửa `.env`, rồi `docker compose up -d`.

## Tên người dùng máy

Tạo `config/users.csv` cạnh `compose.yaml` (UTF-8, không đưa vào git). Web hiện tên bên cạnh folder máy;
sửa file là có hiệu lực ngay, không cần khởi động lại.

```
folder,user
PC01,Nguyen Van A
```

## Nhật ký in

Điền `PRINTER_URL`, `PRINTER_USER`, `PRINTER_PASSWORD` trong `.env` để có trang **In ấn**. App đăng nhập
trang quản trị của máy in Canon (Remote UI) mỗi 10 phút và lưu lại nhật ký in, copy và scan. Máy in chỉ
giữ 100 lệnh gần nhất của mỗi loại. Nhật ký có tên tài liệu và số trang, không có nội dung bản in.

## Cách hoạt động

- App nghe liên tục thông báo SMB. Nếu thông báo có tên file, app chép đúng file đó ngay.
- Có ổ scan (như bộ nhớ của máy in) chỉ báo "có thay đổi" mà không kèm tên. Khi đó app đọc giờ sửa của
  các folder, chỉ mở folder vừa đổi và chép file mới ngay. Sau 10 giây app quét toàn bộ để rà lại.
- App mở file theo cách không cản người khác xóa hay đổi tên file đang được chép.
- Thay đổi được ghi khi file đứng yên 3 giây, để tránh lưu file đang scan dở. File mới bị xóa trước
  đó vẫn được ghi là thêm rồi xóa.
- Quét toàn bộ chỉ để dự phòng: mỗi 5 phút, hoặc mỗi 60 giây khi chưa chắc thông báo hoạt động;
  ngoài ra khi nối lại ổ scan, khi cả folder thay đổi và khi có quá nhiều thay đổi cùng lúc.
- Bản sao lưu theo SHA-256, nội dung trùng chỉ lưu một lần, giữ vô thời hạn. Ngừng lưu khi ổ server
  còn dưới 20 GB.

## Xem file trên web

| Loại | Cách hiện |
|---|---|
| PDF, ảnh | Trình xem có sẵn của trình duyệt |
| `.docx` | `docx-preview`, giữ bố cục gần giống Word |
| `.xlsx`, `.xls`, `.csv`, `.ods` | SheetJS: giá trị, ô gộp, màu nền; không hiện biểu đồ, viền và kiểu chữ |
| `.txt`, `.log`, `.md`, `.json`, `.xml` | Chữ thuần |
| Còn lại, gồm `.doc` cũ và HTML | Chỉ tải về |

Word, Excel và chữ được vẽ trên máy người xem, trong một khung cô lập không đọc được phiên đăng nhập
và không gọi được ra ngoài. Server chỉ gửi file, không chuyển đổi gì.

## Giới hạn

- Không biết máy hay người nào đã thao tác. "Máy" là tên folder trên ổ scan.
- File bị xóa trước khi app kịp mở có thể chỉ còn tên trong lịch sử ("Không kịp lưu"). Nếu ổ scan không
  báo tên file thì file đó có thể không được ghi.
- Khi app tắt hoặc mất kết nối, file tạo rồi xóa trong lúc đó không được ghi.
- Không theo dõi `Thumbs.db`, `desktop.ini`, `~$*` và share ẩn (`$`).

## Sao lưu

Mọi dữ liệu nằm trong volume `server-track_data`. `docker compose down -v` sẽ **xóa hết lịch sử**;
dùng `docker compose down` nếu chỉ muốn dừng.

## Phát triển

```bash
pip install -r requirements-dev.txt
pytest && ruff check . && mypy server_track
```
