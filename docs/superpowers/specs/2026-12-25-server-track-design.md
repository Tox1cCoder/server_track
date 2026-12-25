# Server Track: thiết kế

Ngày: 2026-12-25. Trạng thái: chờ duyệt.

## Mục đích

Web app cho quản trị, theo dõi ổ scan LAN `SCAN_HOST` theo kiểu git: file nào thêm, sửa, xóa;
lịch sử từng file; mở lại được bản cũ và file đã xóa; nhóm theo máy và folder.
Chạy Docker trên `APP_HOST`, máy khác trong LAN truy cập bằng IP.

## Hiện trạng (đo ngày 2026-12-25)

- Share `users`: 48 folder, đa số tên `MayNN`. 555 file, 1,13 GB, file lớn nhất 166 MB,
  472 file là PDF. 58 file có ngày sửa trong 7 ngày gần nhất. Quét hết metadata mất 9 giây.
- Share `share`: có `folder/` và `ScanHai/`, rất ít file.
- Server: Docker 28.1.1, Compose 2.35.1, trống 640 GB. Port 8160 chưa dùng.

## Phạm vi

Có:

- Timeline thêm / sửa / xóa / đổi tên, lọc theo máy, loại thay đổi, ngày và tên file.
- Cây máy > folder > file, bật tắt hiển thị file đã xóa.
- Lịch sử từng file, xem hoặc tải mọi phiên bản đã lưu.
- Một tài khoản đăng nhập duy nhất.
- Trang trạng thái: lần quét gần nhất, lỗi kết nối, dung lượng đã dùng.

Không có:

- Biết ai hoặc máy nào đã thao tác. "Máy" là tên folder trên ổ scan.
- Ghi, xóa hoặc khôi phục trực tiếp lên ổ scan. Muốn khôi phục thì tải file về.
- So sánh nội dung bên trong PDF.
- Phân quyền nhiều người dùng.

## Cách tiếp cận

| Cách | Đánh đổi |
|---|---|
| **A. Nghe thông báo SMB + quét bù (đã chọn)** | Gần tức thì, không cài gì lên .30; không biết ai thao tác |
| B. Chỉ quét định kỳ | Đơn giản nhất, phát hiện chậm hơn |
| C. A + audit log trên .30 | Có thể biết user/IP, nhưng phải cấu hình .30 và chưa rõ có hỗ trợ |

Người dùng chọn A vì không bắt buộc phải biết máy nào thao tác.

## Hoạt động

1. App nghe liên tục thông báo SMB và xem ngay đúng file được báo. Ổ scan thật không báo tên file, nên
   app dựa vào giờ sửa của folder để chỉ mở folder vừa đổi. Quét toàn bộ mỗi 5 phút (60 giây
   khi chưa chắc thông báo hoạt động) để dự phòng.
2. Mỗi lần xem hoặc quét, app so kích thước và thời gian sửa với trạng thái trước. File mới hoặc đã đổi được tải về,
   tính SHA-256 và lưu theo hash; nội dung trùng chỉ lưu một lần.
3. File mới được chép ngay, nhưng chỉ ghi vào lịch sử khi đứng yên 3 giây, tránh ghi bản đang scan
   dở. Nếu bị xóa trước đó, app ghi cả hai sự kiện thêm và xóa, kèm bản đã chép nếu kịp.
4. File biến mất và file mới cùng hash trong một lần quét được ghi là đổi tên.
5. Lần quét đầu là mốc ban đầu, không ghi thành hàng trăm sự kiện "thêm".
6. Nếu mất kết nối hoặc một folder không đọc được, app báo lỗi và **không** ghi file trong đó là đã xóa.

Giới hạn: file tạo rồi xóa trước khi app kịp mở thì không mở lại được, và có thể không được ghi. File xóa trước lần quét đầu
cũng vậy.

## Kỹ thuật

- Python, FastAPI, giao diện HTML render từ server, SQLite cho metadata, `smbprotocol` để đọc SMB.
- Một container, một volume chứa database và bản sao file. Địa chỉ `http://APP_HOST:8160`.
- Bỏ qua `Thumbs.db`, `desktop.ini` và file tạm `~$*`.
- Giữ mọi phiên bản vô thời hạn. Ngừng tải bản mới và báo lỗi khi ổ server còn dưới 20 GB.

## Bảo mật

- App chỉ mở file SMB với quyền đọc.
- Mật khẩu SMB và mật khẩu web nằm trong `.env` trên server, không vào git. Mật khẩu web lưu dạng hash.
- Mọi trang và link tải đều cần đăng nhập; giới hạn số lần đăng nhập sai.
- Xem trên web: PDF, ảnh, Word (`.docx`), Excel, text. Word và Excel được vẽ trong khung cô lập ở
  trình duyệt. Loại khác chỉ cho tải về.
- Web chạy HTTP trong LAN, không mở ra internet.
- Khuyến nghị: tạo tài khoản SMB chỉ đọc thay cho Administrator.

## Hoàn thành khi

- Test tự động đạt cho: thêm, sửa, xóa, đổi tên, file đang ghi dở, mất kết nối, truy cập khi chưa đăng nhập.
- Web mở được từ máy khác trong LAN và hiện đủ 48 folder của `users`.
- Thử thật với một file tạm do người dùng tạo: thêm, sửa, xóa, rồi mở lại được từ web.
- Container tự chạy lại sau khi server khởi động lại và giữ nguyên dữ liệu.
