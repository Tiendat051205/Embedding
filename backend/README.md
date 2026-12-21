# Project 9: Hardware-Accelerated Media Transcoding Server (Backend)

## Webcam streaming qua HLS

Trên Raspberry Pi Linux, FFmpeg đọc webcam qua V4L2, mã hóa H.264 và tạo
playlist HLS cùng các đoạn `.ts`. FastAPI phục vụ các file này qua HTTP.
Trang `/stream.html` phát bằng HLS gốc của trình duyệt hoặc hls.js.

Chạy server với một tiến trình Uvicorn như hướng dẫn bên dưới, sau đó mở
`http://<PI_IP>:8000/` và chọn **Streaming** trên thanh điều hướng.
Chọn HW, SW hoặc HW + SW, bấm **Bắt đầu** và **Dừng** để điều khiển webcam.
Chế độ HW + SW đọc webcam một lần và tạo hai đầu ra HLS để xem cạnh nhau.
Chuyển sang Dashboard sẽ đóng trình phát trên trang, phiên FFmpeg tiếp tục
chạy cho đến khi bấm Dừng.

Cấu hình webcam bằng biến môi trường hoặc file `.env` trong thư mục backend

```dotenv
WEBCAM_DEVICE=/dev/video0
WEBCAM_SIZE=1280x720
WEBCAM_FPS=30
```

Chọn thiết bị và độ phân giải mà webcam hỗ trợ. Có thể xem danh sách bằng
`v4l2-ctl --list-devices` và `v4l2-ctl -d /dev/video0 --list-formats-ext`.
Chế độ HW cần FFmpeg hỗ trợ `h264_v4l2m2m` và quyền truy cập thiết bị mã hóa.
Trang phát cần truy cập CDN để tải hls.js nếu trình duyệt không hỗ trợ HLS gốc.

Các API điều khiển nhận `POST /api/streams/start` với JSON `{"mode":"hw"}`,
`{"mode":"sw"}` hoặc `{"mode":"both"}`, `POST /api/streams/stop` và
`GET /api/streams/status`. Trạng thái gồm URL playlist theo chế độ khi sẵn
sàng và số liệu FFmpeg của đầu ra video đầu tiên. Mỗi lần chỉ chạy một phiên
webcam. Các đoạn HLS được lưu trong `STORAGE_DIR/live/` và xóa khi
dừng phiên. Nếu FFmpeg không mở được camera, xem trường `error` trong status.

Để so sánh HW và SW, chạy lần lượt với cùng cấu hình webcam. HLS có độ trễ do
chia đoạn và bộ đệm trình duyệt. Đọc FPS từ FFmpeg trong status, không dùng
tốc độ phát trên trình duyệt làm tốc độ mã hóa tối đa. Queue chuyển mã file
vẫn có thể chạy đồng thời với webcam và ảnh hưởng số liệu, vì vậy hãy để
queue rảnh khi đo.

Backend REST API và Job Queue Worker (`Concurrency = 1`) cho hệ thống chuyển mã video tăng tốc phần cứng trên **Raspberry Pi 4 (Linux)**.

## Kiến trúc & Tính năng chính
- **FastAPI + Uvicorn** (`0.0.0.0:8000`), bật sẵn CORS (`*`) cho Web UI.
- **SQLite ở chế độ WAL** (`journal_mode=WAL`, `busy_timeout=5000`) cho phép API và Worker đọc/ghi đồng thời không bị `database is locked`.
- **Sequential Queue Worker (`Concurrency = 1`)**: xử lý tuần tự từng job một để không làm nghẽn bộ mã hóa phần cứng V4L2 M2M (`/dev/video11`) trên Raspberry Pi 4.
  - Chế độ `"hw"`: `-c:v h264_v4l2m2m` (kèm `-b:v`, `-pix_fmt yuv420p`, `-movflags +faststart`).
  - Chế độ `"sw"`: `-c:v libx264 -preset medium` (kèm `-pix_fmt yuv420p`, `-movflags +faststart`).
  - Tự động dùng `-c:a copy` với âm thanh tương thích MP4 (`aac`, `mp3`) và chuyển sang `-c:a aac` nếu video nguồn dùng codec khác (ví dụ `.webm` Opus/Vorbis).
  - Đọc tiến độ ổn định qua `-progress pipe:1 -nostats`, throttle cập nhật SQLite ~0.75s/lần.
  - Tự động phục hồi các job bị treo ở trạng thái `Processing` (chuyển sang `Failed` và dọn file output dở dang) khi server khởi động lại.
- **Upload Streaming Chunk**: ghi từng chunk 1 MiB trực tiếp xuống ổ USB 3.0 để không tràn RAM trên Pi 4 khi upload video 1080p dung lượng lớn.
- **HTTP Range Requests (`206 Partial Content`)**: hỗ trợ tua mượt trực tiếp trên thẻ `<video>` HTML5 và tùy chọn `?download=true` để tải xuống.
- **Hardware Telemetry**: đọc nhiệt độ Pi bằng `vcgencmd measure_temp` (tự fallback sang `/sys/class/thermal/thermal_zone0/temp` hoặc trả về `null` kèm cảnh báo nếu chạy trên máy thường), kết hợp `psutil` đo CPU, RAM và dung lượng trống ổ USB.

---

## Cấu trúc thư mục
```text
.
├── main.py           # Khởi tạo FastAPI, CORS, lifespan và các REST API endpoints
├── config.py         # Đọc cấu hình từ .env và tự tạo uploads/, outputs/
├── database.py       # Lớp truy cập SQLite (WAL mode, atomic claim, crash recovery)
├── worker.py         # Background Queue Worker (Concurrency = 1) gọi ffprobe & ffmpeg
├── metrics.py        # Thu thập nhiệt độ Pi (vcgencmd), CPU, RAM, dung lượng ổ cứng
├── schemas.py        # Pydantic models cho response API
├── requirements.txt  # Thư viện Python cần cài đặt
├── .env.example      # File cấu hình mẫu
└── README.md         # Tài liệu hướng dẫn cài đặt & sử dụng API
```

---

## 1. Cài đặt & Chạy trên Raspberry Pi 4

### Yêu cầu hệ thống
- Raspberry Pi OS (64-bit hoặc 32-bit) / Linux với Python 3.10+.
- Đã cài đặt `ffmpeg` và `ffprobe` (kiểm tra hỗ trợ V4L2 bằng lệnh `ffmpeg -encoders | grep h264_v4l2m2m`).
- User chạy server thuộc nhóm `video` để truy cập `/dev/video11` và `vcgencmd`:
  ```bash
  sudo usermod -aG video $USER
  ```
- Ổ cứng gắn ngoài USB 3.0 đã được mount (ví dụ `/mnt/usb`) và user có quyền ghi:
  ```bash
  sudo mkdir -p /mnt/usb/transcode_data
  sudo chown -R $USER:$USER /mnt/usb/transcode_data
  ```

### Tạo môi trường ảo (`venv`) và cài thư viện
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### Cấu hình file `.env`
```bash
cp .env.example .env
nano .env
```
Chỉnh `STORAGE_DIR` trỏ tới ổ USB 3.0 (ví dụ `/mnt/usb/transcode_data`) và `FFMPEG_PATH` / `FFPROBE_PATH` (ví dụ `/usr/local/bin/ffmpeg` hoặc `ffmpeg`).

### Khởi chạy server
```bash
source .venv/bin/activate
python main.py
```
Hoặc chạy trực tiếp bằng Uvicorn (khuyến nghị giữ `--workers 1` để đảm bảo chỉ có đúng 1 Queue Worker chạy trên Pi 4):
```bash
uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1
```
Truy cập Swagger UI tại: `http://<PI_IP>:8000/docs`

---

## 2. Tài liệu API (cho Web UI)

Base URL mặc định: `http://<PI_IP>:8000`

### 2.1. Upload & Tạo job transcode
- **Endpoint:** `POST /api/transcode`
- **Content-Type:** `multipart/form-data`
- **Form fields:**
  - `file`: File video (`.mp4`, `.mkv`, `.mov`, `.avi`, `.webm`)
  - `mode`: `"hw"` (`h264_v4l2m2m`) hoặc `"sw"` (`libx264`)
- **Response (`201 Created`):**
```json
{
  "job_id": "a9c1f2b8-1e72-4d4a-94c6-7f2a15e2a0f1",
  "id": "a9c1f2b8-1e72-4d4a-94c6-7f2a15e2a0f1",
  "original_filename": "demo_1080p.mp4",
  "mode": "hw",
  "status": "Pending",
  "progress": 0.0,
  "fps": 0.0,
  "duration_sec": null,
  "elapsed_sec": null,
  "error_message": null,
  "created_at": "2026-12-15T14:40:00.123456+00:00",
  "started_at": null,
  "completed_at": null
}
```

### 2.2. Danh sách tất cả job (mới nhất lên đầu)
- **Endpoint:** `GET /api/jobs`
- **Response (`200 OK`):**
```json
[
  {
    "id": "a9c1f2b8-1e72-4d4a-94c6-7f2a15e2a0f1",
    "original_filename": "demo_1080p.mp4",
    "mode": "hw",
    "status": "Processing",
    "progress": 42.5,
    "fps": 48.2,
    "duration_sec": 60.0,
    "elapsed_sec": 12.41,
    "error_message": null,
    "created_at": "2026-12-15T14:40:00.123456+00:00",
    "started_at": "2026-12-15T14:40:00.200000+00:00",
    "completed_at": null
  }
]
```

### 2.3. Chi tiết tiến độ 1 job (polling realtime)
- **Endpoint:** `GET /api/jobs/{id}`
- **Response (`200 OK`):**
```json
{
  "id": "a9c1f2b8-1e72-4d4a-94c6-7f2a15e2a0f1",
  "original_filename": "demo_1080p.mp4",
  "mode": "hw",
  "status": "Completed",
  "progress": 100.0,
  "fps": 51.4,
  "duration_sec": 60.0,
  "elapsed_sec": 35.128,
  "error_message": null,
  "created_at": "2026-12-15T14:40:00.123456+00:00",
  "started_at": "2026-12-15T14:40:00.200000+00:00",
  "completed_at": "2026-12-15T14:40:35.328000+00:00"
}
```
- Trả về `404 Not Found` nếu `id` không tồn tại.

### 2.4. Thông số phần cứng Raspberry Pi (Metrics)
- **Endpoint:** `GET /api/metrics`
- **Response (`200 OK`):**
```json
{
  "temperature_c": 54.2,
  "temperature_source": "vcgencmd",
  "temperature_warning": null,
  "cpu_percent": 28.5,
  "ram_percent": 31.2,
  "ram_used_mb": 1210.4,
  "ram_total_mb": 3882.0,
  "storage": {
    "path": "/mnt/usb/transcode_data",
    "total_gb": 238.47,
    "used_gb": 14.21,
    "free_gb": 212.15,
    "free_mb": 217241.6,
    "used_percent": 6.3
  },
  "timestamp": "2026-12-15T14:41:00.000000+00:00"
}
```

### 2.5. Xem trực tiếp (`<video>`) hoặc Tải file kết quả
- **Endpoint:** `GET /api/download/{id}`
- Hỗ trợ **HTTP Range Requests** (`206 Partial Content`) để thẻ `<video src="http://<PI_IP>:8000/api/download/{id}" controls>` tua được ngay.
- Thêm `?download=true` để ép trình duyệt tải file xuống (`Content-Disposition: attachment`).
- Trả về `409 Conflict` nếu job chưa `Completed`, `404 Not Found` nếu không tồn tại.

---

## 3. Kiểm thử nhanh bằng `curl`

### 1) Xem metrics phần cứng
```bash
curl -s http://localhost:8000/api/metrics | python3 -m json.tool
```

### 2) Upload video và đưa vào hàng đợi (chế độ `sw` hoặc `hw`)
```bash
curl -s -X POST http://localhost:8000/api/transcode \
  -F "file=@sample.mp4" \
  -F "mode=sw" | python3 -m json.tool
```
*(Thay `mode=hw` khi chạy trên Raspberry Pi 4 có `h264_v4l2m2m`.)*

### 3) Xem danh sách hàng đợi
```bash
curl -s http://localhost:8000/api/jobs | python3 -m json.tool
```

### 4) Kiểm tra tiến độ theo `job_id`
```bash
curl -s http://localhost:8000/api/jobs/<JOB_ID> | python3 -m json.tool
```

### 5) Kiểm tra HTTP Range Request (phát trực tiếp) và tải file về
```bash
# Kiểm tra HTTP 206 Partial Content (Range Request)
curl -i -H "Range: bytes=0-1023" http://localhost:8000/api/download/<JOB_ID> --output /dev/null

# Tải file hoàn chỉnh về máy (Content-Disposition: attachment)
curl -L -o output.mp4 "http://localhost:8000/api/download/<JOB_ID>?download=true"
```
