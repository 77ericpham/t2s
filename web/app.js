"use strict";

const $ = (id) => document.getElementById(id);
const RATE = 48000;
const LABEL = { zerotts: "ZeroTTS", vieneu: "VieNeu" };
let state = { engines: [], voices: [], max_text: 5000 };
let active = null; // AbortController của lượt đọc đang chạy

const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
const seconds = (n) => n.toLocaleString("vi-VN", { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + " giây";

async function check(res) {
  if (res.ok) return res;
  const body = await res.json().catch(() => ({}));
  throw new Error(typeof body.detail === "string" ? body.detail : `Máy chủ báo lỗi ${res.status}.`);
}
const friendly = (err) =>
  err instanceof TypeError ? "Mất kết nối tới máy chủ. Hãy kiểm tra ứng dụng còn chạy không." : err.message;

/* ── Trạng thái, danh sách giọng ─────────────────────────────────────────── */

async function refresh() {
  try {
    state = await (await check(await fetch("api/state"))).json();
    renderEngines();
    renderSelects();
    renderVoices();
    updateForm();
  } catch {
    $("engines").replaceChildren(el("li", { textContent: "Không kết nối được máy chủ" }));
    $("engines").firstChild.dataset.state = "error";
    setTimeout(refresh, 3000);
    return;
  }
  if (state.engines.some((e) => e.state === "loading")) setTimeout(refresh, 1500);
}

function renderEngines() {
  $("engines").replaceChildren(...state.engines.map((e) => {
    const text = {
      loading: "đang nạp…",
      ready: e.device?.startsWith("cuda") ? "sẵn sàng (GPU)" : "sẵn sàng (CPU)",
      error: "lỗi khi nạp",
    }[e.state];
    const li = el("li", { textContent: `${LABEL[e.id]}: ${text}`, title: e.error || "" });
    li.dataset.state = e.state;
    return li;
  }));
}

function renderSelects() {
  for (const e of state.engines) {
    const select = $(`voice-${e.id}`);
    const keep = select.value || localStorage.getItem(select.id);
    const group = (label, items) =>
      el("optgroup", { label }, ...items.map((v) => el("option", { value: v.id, textContent: v.name })));
    select.replaceChildren();
    if (state.voices.length) select.append(group("Giọng của tôi", state.voices));
    if (e.presets.length) select.append(group("Giọng có sẵn", e.presets));
    const known = [...select.options].some((o) => o.value === keep);
    if (known) select.value = keep;
    else if (e.presets.length) select.value = e.presets[0].id;
  }
}

function renderVoices() {
  if (!state.voices.length) {
    $("voices").replaceChildren(el("li", { className: "empty", textContent: "Chưa có giọng nào. Thêm giọng bên dưới để cả hai mô hình cùng dùng." }));
    return;
  }
  $("voices").replaceChildren(...state.voices.map((v) => {
    const use = el("button", { type: "button", className: "link", textContent: "Dùng" });
    use.setAttribute("aria-label", `Dùng giọng ${v.name}`);
    use.onclick = () => { pickVoice(v.id); $("text").focus(); };
    const listen = el("button", { type: "button", className: "link", textContent: "Nghe mẫu" });
    listen.setAttribute("aria-label", `Nghe mẫu giọng ${v.name}`);
    const remove = el("button", { type: "button", className: "link", textContent: "Xoá" });
    remove.setAttribute("aria-label", `Xoá giọng ${v.name}`);
    const li = el("li", {}, el("div", { className: "row" }, el("span", { className: "name", textContent: v.name }), use, listen, remove));
    listen.onclick = () => {
      li.querySelector("audio")?.remove();
      li.append(el("audio", { controls: true, autoplay: true, src: `api/voices/${v.id}/audio` }));
    };
    remove.onclick = async () => {
      if (!confirm(`Xoá giọng “${v.name}” và bản ghi âm của nó?`)) return;
      try {
        await check(await fetch(`api/voices/${v.id}`, { method: "DELETE" }));
      } catch (err) {
        $("clone-error").textContent = friendly(err);
      }
      refresh();
    };
    return li;
  }));
}

function pickVoice(id) {
  for (const e of state.engines) {
    const select = $(`voice-${e.id}`);
    if ([...select.options].some((o) => o.value === id)) {
      select.value = id;
      localStorage.setItem(select.id, id);
    }
  }
}

/* ── Đọc văn bản ─────────────────────────────────────────────────────────── */

const mode = () => document.querySelector("input[name=mode]:checked").value;
const chosen = () => (mode() === "both" ? ["zerotts", "vieneu"] : [mode()]);

function updateForm() {
  const ids = chosen();
  document.querySelectorAll("[data-engine]").forEach((n) => (n.hidden = !ids.includes(n.dataset.engine)));
  const length = $("text").value.length;
  const over = length > state.max_text;
  $("count").textContent = `${length.toLocaleString("vi-VN")} / ${state.max_text.toLocaleString("vi-VN")} ký tự`;
  $("count").classList.toggle("error", over);
  const ready = ids.every((id) => state.engines.find((e) => e.id === id)?.state === "ready");
  $("go").disabled = Boolean(active) || !ready || over || !$("text").value.trim();
  $("stop").hidden = !active;
}

/** Phát các khúc PCM nối tiếp nhau ngay khi nhận được. */
class LivePlayer {
  constructor() {
    this.ctx = new AudioContext({ sampleRate: RATE });
    this.next = 0;
  }
  push(pcm) {
    const buffer = this.ctx.createBuffer(1, pcm.length, RATE);
    const out = buffer.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) out[i] = pcm[i] / 32768;
    const source = this.ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(this.ctx.destination);
    if (this.next < this.ctx.currentTime) this.next = this.ctx.currentTime + 0.2;
    source.start(this.next);
    this.next += buffer.duration;
  }
  async finished() {
    while (this.ctx.state === "running" && this.ctx.currentTime < this.next) await new Promise((r) => setTimeout(r, 100));
  }
  close() {
    if (this.ctx.state !== "closed") this.ctx.close();
  }
}

function wavBlob(parts, samples) {
  const header = new DataView(new ArrayBuffer(44));
  const ascii = (at, s) => [...s].forEach((c, i) => header.setUint8(at + i, c.charCodeAt(0)));
  const size = samples * 2;
  ascii(0, "RIFF"); header.setUint32(4, 36 + size, true); ascii(8, "WAVEfmt ");
  header.setUint32(16, 16, true); header.setUint16(20, 1, true); header.setUint16(22, 1, true);
  header.setUint32(24, RATE, true); header.setUint32(28, RATE * 2, true);
  header.setUint16(32, 2, true); header.setUint16(34, 16, true);
  ascii(36, "data"); header.setUint32(40, size, true);
  return new Blob([header, ...parts], { type: "audio/wav" });
}

async function readAloud(engine, text, signal, player) {
  const select = $(`voice-${engine}`);
  const who = `${LABEL[engine]}, ${select.selectedOptions[0].textContent}`;
  const stat = el("span", { className: "stat", textContent: "Đang chuẩn bị…" });
  const out = el("div", { className: "out" });
  $("results").prepend(el("li", {},
    el("div", { className: "head" }, el("span", { className: "who", textContent: who }), stat),
    el("p", { className: "said", textContent: text }), out));
  $("results-title").hidden = false;

  const started = performance.now();
  const parts = [];
  let samples = 0, firstAt = 0, stopped = false;
  try {
    const res = await check(await fetch("api/speech", {
      method: "POST", signal,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ engine, voice: select.value, text }),
    }));
    const reader = res.body.getReader();
    let rest = new Uint8Array(0);
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      firstAt ||= performance.now() - started;
      // Khúc mạng có thể cắt giữa một mẫu 16-bit, nên giữ byte lẻ cho lần sau.
      const bytes = new Uint8Array(rest.length + value.length);
      bytes.set(rest); bytes.set(value, rest.length);
      const even = bytes.length & ~1;
      rest = bytes.slice(even);
      const pcm = new Int16Array(bytes.buffer, 0, even / 2);
      if (!pcm.length) continue;
      parts.push(pcm);
      samples += pcm.length;
      player?.push(pcm);
      stat.textContent = `Đang đọc, đã có ${seconds(samples / RATE)}`;
    }
  } catch (err) {
    if (err.name !== "AbortError") {
      stat.textContent = friendly(err);
      stat.classList.add("error");
      return;
    }
    stopped = true;
  }
  const took = (performance.now() - started) / 1000;
  if (!samples) { stat.textContent = "Đã dừng"; return; }
  stat.textContent = stopped
    ? `Đã dừng ở ${seconds(samples / RATE)}`
    : `Dài ${seconds(samples / RATE)}, tạo trong ${seconds(took)}, có tiếng sau ${Math.round(firstAt).toLocaleString("vi-VN")} ms`;
  const url = URL.createObjectURL(wavBlob(parts, samples));
  out.append(el("audio", { controls: true, src: url }),
    el("a", { href: url, download: `${engine}-${Date.now()}.wav`, textContent: "Tải WAV" }));
}

$("speak").onsubmit = async (event) => {
  event.preventDefault();
  if (active) return;
  const text = $("text").value.trim();
  const ids = chosen();
  active = new AbortController();
  $("speak-error").textContent = "";
  document.querySelectorAll("audio").forEach((a) => a.pause());
  updateForm();
  // Khi so sánh thì không tự phát, để hai bản không chồng tiếng lên nhau.
  const player = ids.length === 1 ? new LivePlayer() : null;
  active.signal.addEventListener("abort", () => player?.close());
  try {
    await Promise.all([...ids].reverse().map((id) => readAloud(id, text, active.signal, player)));
    await player?.finished();
  } catch (err) {
    $("speak-error").textContent = friendly(err);
  } finally {
    player?.close();
    active = null;
    updateForm();
  }
};
$("stop").onclick = () => active?.abort();
$("text").oninput = updateForm;
document.querySelectorAll("input[name=mode]").forEach((r) => (r.onchange = updateForm));
for (const id of Object.keys(LABEL)) {
  const select = $(`voice-${id}`);
  select.onchange = () => {
    localStorage.setItem(select.id, select.value);
    // Giọng nhân bản dùng chung, nên khi so sánh thì chọn cùng giọng cho cả hai.
    if (mode() === "both" && state.voices.some((v) => v.id === select.value)) pickVoice(select.value);
  };
}

/* ── Thêm giọng ──────────────────────────────────────────────────────────── */

let clip = null, recorder = null, ticking = 0;

function setClip(blob) {
  clip = blob;
  const preview = $("preview");
  if (preview.src) URL.revokeObjectURL(preview.src);
  preview.hidden = !blob;
  if (blob) preview.src = URL.createObjectURL(blob);
  else preview.removeAttribute("src");
  $("save").disabled = !blob;
}

$("record").onclick = async () => {
  if (recorder) return recorder.stop();
  $("clone-error").textContent = "";
  if (!navigator.mediaDevices) {
    $("clone-error").textContent = "Trình duyệt chỉ cho ghi âm qua localhost hoặc HTTPS. Bạn vẫn có thể chọn file.";
    return;
  }
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      // Tắt bộ lọc cuộc gọi vì chúng làm méo chất giọng.
      audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1 },
    });
  } catch {
    $("clone-error").textContent = "Không mở được micro. Hãy cho phép trang này dùng micro rồi thử lại.";
    return;
  }
  const chunks = [];
  recorder = new MediaRecorder(stream);
  recorder.ondataavailable = (e) => chunks.push(e.data);
  recorder.onstop = () => {
    clearInterval(ticking);
    stream.getTracks().forEach((t) => t.stop());
    setClip(new Blob(chunks, { type: recorder.mimeType }));
    recorder = null;
    $("record").textContent = "Ghi lại";
    $("record").classList.remove("on");
  };
  const began = Date.now();
  const tick = () => {
    const s = (Date.now() - began) / 1000;
    $("timer").textContent = `${Math.floor(s)} / 30 giây`;
    if (s >= 30) recorder?.stop();
  };
  recorder.start();
  $("file").value = "";
  $("record").textContent = "Dừng ghi";
  $("record").classList.add("on");
  tick();
  ticking = setInterval(tick, 250);
};

$("file").onchange = () => {
  const file = $("file").files[0];
  if (!file) return;
  recorder?.stop();
  $("clone-error").textContent = "";
  $("timer").textContent = file.name;
  setClip(file);
};

$("clone").onsubmit = async (event) => {
  event.preventDefault();
  if (!clip) return;
  const body = new FormData();
  body.append("name", $("name").value);
  body.append("audio", clip, "recording");
  $("save").disabled = true;
  $("clone-error").textContent = "";
  try {
    const voice = await (await check(await fetch("api/voices", { method: "POST", body }))).json();
    $("clone").reset();
    $("timer").textContent = "";
    $("record").textContent = "Ghi âm";
    setClip(null);
    await refresh();
    pickVoice(voice.id);
  } catch (err) {
    $("clone-error").textContent = friendly(err);
    $("save").disabled = false;
  }
};

refresh();
