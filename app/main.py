from __future__ import annotations

import os

# Hai mô hình đều công khai. Không gửi token đã lưu, vì token hết hạn làm lỗi cả lượt tải công khai.
os.environ.setdefault("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")

import asyncio
import logging
import shutil
import tempfile
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .engines import SAMPLE_RATE, build_engines
from .voices import BadRecording

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("t2s")

ROOT = Path(__file__).resolve().parent.parent
MAX_TEXT = 5000
MAX_UPLOAD = 25 * 1024 * 1024

store, engines = build_engines(
    Path(os.environ.get("T2S_DATA", ROOT / "data")), os.environ.get("T2S_DEVICE", "auto")
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    for engine in engines.values():
        engine.start()
    yield
    for engine in engines.values():
        engine.shutdown()


app = FastAPI(title="t2s", lifespan=lifespan)


@app.get("/api/state")
def state() -> dict:
    return {
        "engines": [
            {"id": e.id, "label": e.label, "state": e.state, "error": e.error,
             "device": e.device, "presets": e.presets}
            for e in engines.values()
        ],
        "voices": store.list(),
        "max_text": MAX_TEXT,
    }  # fmt: skip


class SpeechRequest(BaseModel):
    engine: str
    voice: str
    text: str = Field(max_length=MAX_TEXT)


@app.post("/api/speech")
async def speech(req: SpeechRequest) -> StreamingResponse:
    """Trả PCM 16-bit mono 48 kHz, gửi dần trong lúc mô hình đang đọc."""
    engine = engines.get(req.engine)
    if engine is None:
        raise HTTPException(404, "Không có mô hình này.")
    if engine.state != "ready":
        raise HTTPException(503, engine.error or f"{engine.label} đang được nạp, vui lòng chờ.")
    if not any(c.isalnum() for c in req.text):
        raise HTTPException(422, "Hãy nhập văn bản cần đọc.")
    if not engine.has_voice(req.voice):
        raise HTTPException(404, "Không tìm thấy giọng này. Có thể nó đã bị xoá.")

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes | BaseException | None] = asyncio.Queue()
    cancelled = threading.Event()

    def push(item: bytes | BaseException | None) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, item)

    job = engine.run(req.text, req.voice, push, cancelled)
    job.add_done_callback(lambda f: push(None if f.cancelled() else f.exception()))

    # Chờ khúc đầu tiên trước khi trả lời, để lỗi vẫn ra được mã HTTP đúng.
    first = await queue.get()
    if not isinstance(first, bytes):
        log.error("%s không tạo được âm thanh", engine.label, exc_info=first)
        raise HTTPException(500, f"{engine.label} không tạo được âm thanh từ văn bản này.")

    async def body():
        item = first
        try:
            while item is not None:
                if isinstance(item, BaseException):
                    raise item  # ngắt kết nối, trình duyệt sẽ báo lỗi thay vì nhận file cụt
                yield item
                item = await queue.get()
        finally:
            cancelled.set()

    return StreamingResponse(
        body(),
        media_type="application/octet-stream",
        headers={"X-Sample-Rate": str(SAMPLE_RATE), "Cache-Control": "no-store"},
    )


@app.post("/api/voices", status_code=201)
async def add_voice(name: str = Form(max_length=60), audio: UploadFile = File()) -> dict:
    name = name.strip()
    if not name:
        raise HTTPException(422, "Hãy đặt tên cho giọng.")
    if audio.size is None or audio.size > MAX_UPLOAD:
        raise HTTPException(413, "File quá lớn. Giới hạn là 25 MB.")

    def save() -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            upload = Path(tmp) / "upload"
            with upload.open("wb") as f:
                shutil.copyfileobj(audio.file, f)
            return store.add(name, upload)

    try:
        return await run_in_threadpool(save)
    except BadRecording as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/voices/{voice}/audio")
def voice_audio(voice: str) -> FileResponse:
    if store.get(voice) is None:
        raise HTTPException(404, "Không tìm thấy giọng này.")
    return FileResponse(store.reference(voice), media_type="audio/wav")


@app.delete("/api/voices/{voice}", status_code=204)
def delete_voice(voice: str) -> None:
    if not store.delete(voice):
        raise HTTPException(404, "Không tìm thấy giọng này.")


app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")
