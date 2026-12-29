"""Hai mô hình TTS sau cùng một giao diện, mỗi mô hình chạy trong một tiến trình riêng.

Phải tách tiến trình: PyTorch giữ trạng thái ngẫu nhiên của CUDA chung cho cả tiến trình, và lúc
một mô hình ghi CUDA graph thì mô hình kia không được cấp phát bộ nhớ GPU. Chung một tiến trình
thì VieNeu lỗi ngay khi nạp sau ZeroTTS.
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import numpy as np

from .voices import VoiceStore

log = logging.getLogger("t2s")

SAMPLE_RATE = 48_000
WARMUP_TEXT = "Xin chào các bạn."


# ── Phía máy chủ ────────────────────────────────────────────────────────────


class Engine:
    """Điều khiển tiến trình của một mô hình. Các lượt đọc xếp hàng, chạy lần lượt."""

    def __init__(self, model: type[Model], store: VoiceStore, device: str):
        self.id = model.id
        self.label = model.label
        self.device: str | None = None
        self.state = "loading"
        self.error: str | None = None
        self.presets: list[dict] = []
        self._model = model
        self._store = store
        self._requested_device = device
        self._process: mp.process.BaseProcess | None = None
        self._closing = False
        self._runner = ThreadPoolExecutor(max_workers=1, thread_name_prefix=self.id)

    def start(self) -> None:
        self._runner.submit(self._launch)

    def _launch(self) -> None:
        if self._closing:
            return
        self.state, self.error = "loading", None
        context = mp.get_context("spawn")
        self._conn, child = context.Pipe()
        self._cancel = context.Event()
        self._process = context.Process(
            target=_serve,
            args=(self._model, self._store.root, self._requested_device, child, self._cancel),
            name=self.id,
            daemon=True,
        )
        self._process.start()
        child.close()  # để nhận được EOF khi tiến trình con chết
        try:
            kind, value = self._conn.recv()
        except EOFError:
            kind, value = "failed", "Tiến trình mô hình dừng đột ngột khi nạp."
        if kind == "ready":
            self.device, self.presets = value
            self.state = "ready"
            log.info("%s sẵn sàng trên %s", self.label, self.device)
        else:
            self.state, self.error = "error", value

    def shutdown(self) -> None:
        self._closing = True
        if self._process is not None:
            self._process.terminate()
        self._runner.shutdown(wait=False, cancel_futures=True)

    def has_voice(self, voice: str) -> bool:
        return any(p["id"] == voice for p in self.presets) or self._store.get(voice) is not None

    def run(
        self,
        text: str,
        voice: str,
        on_chunk: Callable[[bytes], None],
        cancelled: threading.Event,
    ) -> Future:
        """Xếp hàng một lượt đọc. `on_chunk` nhận PCM 16-bit, gọi từ luồng nền."""

        def job() -> None:
            if cancelled.is_set():
                return
            self._cancel.clear()
            try:
                self._conn.send((text, voice))
                while True:
                    kind, value = self._conn.recv()
                    if kind == "done":
                        return
                    if kind == "failed":
                        raise RuntimeError(value)
                    if cancelled.is_set():
                        self._cancel.set()  # vẫn đọc tiếp tới "done" để đường ống sạch
                    else:
                        on_chunk(value)
            except (EOFError, OSError) as exc:
                log.error("Tiến trình %s đã chết, đang nạp lại", self.label)
                self.state = "loading"
                self.start()
                raise RuntimeError(f"Tiến trình {self.label} dừng đột ngột.") from exc

        return self._runner.submit(job)


# ── Phía tiến trình con ─────────────────────────────────────────────────────


def _serve(model_type: type[Model], voices_root: Path, requested: str, conn, cancel) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        device = _pick_device(requested)
        model = model_type(VoiceStore(voices_root), device)
        for _ in model.generate(WARMUP_TEXT, model.presets[0]["id"]):
            pass
    except Exception as exc:
        log.exception("Không nạp được %s", model_type.label)
        conn.send(("failed", f"{type(exc).__name__}: {exc}"))
        return
    conn.send(("ready", (device, model.presets)))

    while True:
        try:
            text, voice = conn.recv()
        except (EOFError, KeyboardInterrupt):
            return
        chunks = model.generate(text, voice)
        try:
            for chunk in chunks:
                if cancel.is_set():
                    break
                pcm = np.clip(np.asarray(chunk, dtype=np.float32).reshape(-1), -1, 1) * 32767
                if pcm.size:
                    conn.send(("chunk", pcm.astype("<i2").tobytes()))
            chunks.close()
            conn.send(("done", None))
        except Exception as exc:
            log.exception("%s lỗi khi đọc", model_type.label)
            conn.send(("failed", f"{type(exc).__name__}: {exc}"))


def _pick_device(requested: str) -> str:
    if requested != "auto":
        return requested
    import torch

    return "cuda" if torch.cuda.is_available() else "cpu"


class Model:
    id: str
    label: str
    presets: list[dict]

    def __init__(self, store: VoiceStore, device: str):
        raise NotImplementedError

    def generate(self, text: str, voice: str) -> Iterator[np.ndarray]:
        raise NotImplementedError


class ZeroModel(Model):
    id = "zerotts"
    label = "ZeroTTS"

    def __init__(self, store: VoiceStore, device: str):
        from zerotts import ZeroTTS

        self.store = store
        self._cloned: dict[str, object] = {}
        self._tts = ZeroTTS.from_pretrained("zeroweight-ai/ZeroTTS", device=device)
        presets = []
        for name in self._tts.list_voices():
            v = self._tts.load_voice(name)
            presets.append({"id": name, "name": v.display_name or name})
        # maichi là giọng mặc định của tác giả
        self.presets = sorted(presets, key=lambda p: p["id"] != "maichi")

    def _voice(self, voice: str):
        if self.store.get(voice) is None:
            return voice
        if voice not in self._cloned:
            from zerotts.voices import load_voice_dir

            packs = self.store.dir(voice) / "zerotts"
            if (packs / voice / "voice.npz").exists():
                self._cloned[voice] = load_voice_dir(packs / voice, voice)
            else:
                self._cloned[voice] = self._tts.clone_voice(
                    str(self.store.reference(voice)), name=voice, voices_dir=packs
                )
        return self._cloned[voice]

    def generate(self, text: str, voice: str) -> Iterator[np.ndarray]:
        from zerotts import normalize_vi_text
        from zerotts.chunking import chunk_text, clean_segment_punctuation, normalize_punctuation

        resolved = self._voice(voice)
        pause = 0.0
        for paragraph in filter(None, (p.strip() for p in text.splitlines())):
            # Mô hình được huấn luyện theo câu, nên văn bản dài phải cắt nhỏ.
            spoken = normalize_punctuation(normalize_vi_text(paragraph))
            for segment in chunk_text(spoken, max_chunk_sec=15):
                segment = clean_segment_punctuation(segment)
                if not any(c.isalnum() for c in segment):
                    continue
                if pause:
                    yield np.zeros(int(pause * SAMPLE_RATE), dtype=np.float32)
                yield from self._tts.synthesize_stream(segment, voice=resolved)
                pause = 0.2
            if pause:
                pause = 0.45


class VieneuModel(Model):
    id = "vieneu"
    label = "VieNeu v3 Turbo"

    def __init__(self, store: VoiceStore, device: str):
        from vieneu import Vieneu

        self.store = store
        self._tts = Vieneu(device=device)
        self.presets = [
            {"id": vid, "name": label.replace("⭐", "").strip()}
            for label, vid in self._tts.list_preset_voices()
        ]

    def generate(self, text: str, voice: str) -> Iterator[np.ndarray]:
        if self.store.get(voice) is not None:
            # VieNeu tự nhớ đặc trưng giọng theo nội dung file, lần sau không phải tính lại.
            yield from self._tts.infer_stream(text, ref_audio=str(self.store.reference(voice)))
        else:
            yield from self._tts.infer_stream(text, voice=voice)


def build_engines(data_dir: Path, device: str) -> tuple[VoiceStore, dict[str, Engine]]:
    store = VoiceStore(data_dir / "voices")
    return store, {m.id: Engine(m, store, device) for m in (ZeroModel, VieneuModel)}
