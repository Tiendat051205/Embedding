# Home Transcoder cho Raspberry Pi 4

Chuyển mã video (HW/SW), cắt đoạn, benchmark, stream webcam HLS và công suất **ước lượng**.
Server chạy trên Pi, bạn mở web trên máy tính qua Tailscale.

## Cross-compile FFmpeg (yêu cầu 1, chạy trên PC x86-64 có Docker)
Pi phải dùng Raspberry Pi OS 64-bit. Xem tên bản trên Pi: `grep CODENAME /etc/os-release`.

    unzip transcoder-pi4.zip && cd backend/scripts
    SUITE=bookworm bash build_ffmpeg_cross.sh        # hoặc SUITE=trixie
    scp ffmpeg-pi/ff* <user>@<pi>:~

Trên Pi:

    sudo apt install -y libx264-dev v4l-utils
    sudo install -m755 ~/ffmpeg ~/ffprobe /usr/local/bin/
    ffmpeg -encoders | grep h264_v4l2m2m
    ffmpeg -filters | grep libvmaf

Trong `.env`: `FFMPEG_PATH=/usr/local/bin/ffmpeg`, `FFPROBE_PATH=/usr/local/bin/ffprobe`.

## Độ phân giải và bitrate
- Chọn được cho cả chuyển mã và streaming: gốc, 1080p, 720p, 480p, 360p; 1–8 Mbps hoặc mặc định
  (`HW_VIDEO_BITRATE`). Không phóng to video nhỏ hơn mức đã chọn.
- HW và SW dùng cùng bitrate mục tiêu. Bộ mã hóa phần cứng tối đa 1080p: video 4K phải chọn 1080p trở xuống.

## Làm benchmark (yêu cầu 3)
1. Dừng stream, chọn video dài ít nhất 30 s, chế độ **HW + SW**, độ phân giải và bitrate.
2. Đợi cả 2 job xong, rồi bấm Measure cho từng job (PSNR/VMAF, so ở kích thước video gốc).
3. Lặp lại với 1080p, 720p, 480p.
4. Bấm **Tải báo cáo (.md)** để lấy bảng số liệu, rồi tự viết phần nhận xét.

## 1. Chép code vào Pi (chạy trên máy tính)
    scp transcoder-pi4.zip <user>@<tên-pi-tailscale>:~
    ssh <user>@<tên-pi-tailscale>

## 2. Cài đặt (chạy trên Pi)
    sudo apt update && sudo apt install -y ffmpeg python3-venv unzip v4l-utils
    sudo usermod -aG video $USER      # đăng xuất rồi SSH lại
    unzip transcoder-pi4.zip && cd ~/backend
    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    cp .env.example .env && nano .env

Trong `.env`: đặt `STORAGE_DIR` (ổ USB, ví dụ `/mnt/usb/transcode_data`, hoặc `./transcode_data`).
Với ổ USB: `sudo mkdir -p /mnt/usb/transcode_data && sudo chown -R $USER:$USER /mnt/usb/transcode_data`

Đang dùng bản cũ: dừng server cũ, giải nén vào thư mục khác, chép `.env` và `transcode.db` cũ sang.
Database được tự thêm cột mới.

## 3. Chạy
    .venv/bin/python main.py

Trên máy tính, mở một terminal khác và giữ nó chạy:

    ssh -L 8000:localhost:8000 <user>@<tên-pi-tailscale>

Rồi mở http://localhost:8000 (cổng 8000 bận thì dùng `-L 8080:localhost:8000`).
Server mặc định chỉ nghe `127.0.0.1` nên chỉ vào được qua SSH. Muốn vào thẳng bằng IP Tailscale:
đặt `HOST=0.0.0.0`, nhưng khi đó mọi máy cùng mạng LAN cũng vào được và web không có đăng nhập.

## 4. Tự chạy khi khởi động (tùy chọn, chạy trong ~/backend)
    sudo tee /etc/systemd/system/transcoder.service >/dev/null <<UNIT
    [Unit]
    After=network.target
    [Service]
    User=$USER
    WorkingDirectory=$PWD
    ExecStart=$PWD/.venv/bin/python main.py
    Restart=on-failure
    [Install]
    WantedBy=multi-user.target
    UNIT
    sudo systemctl daemon-reload && sudo systemctl enable --now transcoder

Xem log: `journalctl -u transcoder -f`

## Công suất được tính thế nào
- `psutil` đọc tải CPU mỗi giây, sau đó đưa vào đa thức hồi quy của Pi 4B lấy từ
  [Joular Core](https://github.com/joular/joularcore) (LGPL-3.0, cùng nhóm với PowerJoular).
- Mỗi job lưu công suất trung bình. Năng lượng = công suất × thời gian; hiệu suất = FPS / W.
- **Đây là ước lượng, không phải số đo.** Mô hình chỉ dựa trên tải CPU: không thấy bộ mã hóa phần cứng,
  ổ USB, webcam, Wi-Fi. Công suất chế độ HW vì vậy nhiều khả năng thấp hơn thực tế, nên không dùng
  để kết luận HW tiết kiệm điện hơn SW bao nhiêu. Trong báo cáo hãy ghi rõ là "ước lượng".
- Số liệu gồm cả tải của mọi tiến trình khác. Khi benchmark: chạy một job, tắt stream, dùng video dài
  (job dưới 1 giây không có số).

## Thay đổi so với bản cũ
- Gộp `stream_manager.py` + `stream_api.py` thành `stream.py`; `stream.js` và JS trong HTML thành `app.js`.
- HW/SW dùng chung một hàm tạo tham số encoder; bỏ code Range viết tay (dùng `FileResponse`).
- Áp dụng sẵn `apply_trim_patch.py` (trước đó web gửi Start/End nhưng backend bỏ qua), rồi xóa script.
- PSNR/VMAF của clip đã cắt được so đúng đoạn gốc.
- Ô nhập công suất tay được thay bằng ước lượng tự động; bỏ CORS, ô địa chỉ API và `stream.html`.

Nếu đã cross-compile thì FFmpeg trong `/usr/local/bin` được dùng thay cho bản apt.
