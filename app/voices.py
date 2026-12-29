"""Lưu giọng người dùng đã nhân bản: một thư mục cho mỗi giọng, gồm bản ghi gốc và meta."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
import uuid
import wave
from pathlib import Path

MIN_SECONDS = 3.0
MAX_SECONDS = 30
_ID = re.compile(r"v_[0-9a-f]{8}")


class BadRecording(ValueError):
    """Bản ghi không dùng được; thông điệp hiển thị thẳng cho người dùng."""


class VoiceStore:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def dir(self, voice: str) -> Path:
        if not _ID.fullmatch(voice):
            raise KeyError(voice)
        return self.root / voice

    def reference(self, voice: str) -> Path:
        return self.dir(voice) / "reference.wav"

    def get(self, voice: str) -> dict | None:
        if not _ID.fullmatch(voice):
            return None
        try:
            return json.loads((self.root / voice / "meta.json").read_text("utf-8"))
        except FileNotFoundError:
            return None

    def list(self) -> list[dict]:
        found = [self.get(p.name) for p in self.root.iterdir() if p.is_dir()]
        return sorted(filter(None, found), key=lambda m: m["created"], reverse=True)

    def add(self, name: str, upload: Path) -> dict:
        voice = f"v_{uuid.uuid4().hex[:8]}"
        target = self.dir(voice)
        target.mkdir()
        try:
            seconds = _convert(upload, self.reference(voice))
            meta = {"id": voice, "name": name, "seconds": round(seconds, 1), "created": time.time()}
            (target / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), "utf-8")
            return meta
        except BaseException:
            shutil.rmtree(target, ignore_errors=True)
            raise

    def delete(self, voice: str) -> bool:
        if self.get(voice) is None:
            return False
        shutil.rmtree(self.dir(voice))
        return True


def _convert(source: Path, target: Path) -> float:
    """Chuyển mọi định dạng ghi âm về WAV mono 48 kHz, bỏ khoảng lặng ở đầu, tối đa 30 giây."""
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-y",
        "-protocol_whitelist", "file", "-i", str(source),
        "-map", "0:a:0", "-af", "silenceremove=start_periods=1:start_threshold=-50dB",
        "-ac", "1", "-ar", "48000", "-t", str(MAX_SECONDS), "-c:a", "pcm_s16le", str(target),
    ]  # fmt: skip
    try:
        result = subprocess.run(command, capture_output=True, timeout=60)
    except subprocess.TimeoutExpired as exc:
        raise BadRecording("Xử lý file quá lâu. Hãy thử một đoạn ghi ngắn hơn.") from exc
    if result.returncode != 0 or not target.exists():
        raise BadRecording("Không đọc được âm thanh trong file này. Hãy dùng WAV, MP3, M4A hoặc WebM.")
    with wave.open(str(target)) as w:
        seconds = w.getnframes() / w.getframerate()
    if seconds < MIN_SECONDS:
        raise BadRecording(
            f"Đoạn ghi chỉ có {seconds:.1f} giây tiếng nói. Cần ít nhất {MIN_SECONDS:.0f} giây, tốt nhất là 10–30 giây."
        )
    return seconds
