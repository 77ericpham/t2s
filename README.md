# Đọc tiếng Việt

Web app chuyển văn bản tiếng Việt thành giọng nói bằng [ZeroTTS](https://github.com/zeroweight-ai/ZeroTTS) và [VieNeu-TTS v3 Turbo](https://github.com/pnnbao97/VieNeu-TTS). Có thể nhân bản giọng từ một đoạn ghi âm 3–30 giây và nghe so sánh hai mô hình.

## Chạy

Cần [uv](https://docs.astral.sh/uv/) và `ffmpeg`.

```bash
./run.sh
```

Mở http://localhost:7860. Lần đầu app tải thư viện và trọng số mô hình nên sẽ lâu hơn.

| Biến môi trường | Mặc định | Ý nghĩa |
|---|---|---|
| `PORT` | `7860` | Cổng |
| `HOST` | `127.0.0.1` | Địa chỉ lắng nghe. App không có đăng nhập, nên đừng mở ra mạng ngoài khi chưa đặt lớp xác thực phía trước |
| `T2S_DEVICE` | `auto` | `auto`, `cuda` hoặc `cpu` |
| `CUDA_VISIBLE_DEVICES` | GPU ít dùng bộ nhớ nhất | Chọn GPU |
| `T2S_DATA` | `data` | Nơi lưu giọng đã nhân bản |

Trình duyệt chỉ cho ghi âm qua `localhost` hoặc HTTPS. Nếu app chạy trên máy chủ từ xa, hãy chuyển tiếp cổng về máy mình:

```bash
ssh -L 7860:localhost:7860 <máy chủ>
```

## API

`POST /api/speech` trả PCM 16-bit mono 48 kHz, gửi dần trong lúc đọc:

```bash
curl -s localhost:7860/api/speech -H 'Content-Type: application/json' \
  -d '{"engine": "zerotts", "voice": "maichi", "text": "Xin chào các bạn."}' \
  | ffmpeg -f s16le -ar 48000 -ac 1 -i - out.wav
```

`GET /api/state` liệt kê mô hình (`zerotts`, `vieneu`) và mã các giọng.

## Cấu trúc

- `app/main.py`: các đường API
- `app/engines.py`: hai mô hình, mỗi mô hình một tiến trình riêng
- `app/voices.py`: lưu và chuẩn hoá bản ghi âm
- `web/`: giao diện, không cần bước build
- `data/voices/`: bản ghi âm và giọng đã nhân bản; đây là dữ liệu cá nhân, đã có trong `.gitignore`
