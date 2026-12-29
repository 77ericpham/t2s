#!/usr/bin/env bash
# Chạy web app. Tuỳ chọn qua biến môi trường:
#   PORT=7860  HOST=127.0.0.1  T2S_DEVICE=auto|cuda|cpu  CUDA_VISIBLE_DEVICES=<số GPU>
set -euo pipefail
cd "$(dirname "$0")"

export CUDA_DEVICE_ORDER=PCI_BUS_ID
if [[ -z "${CUDA_VISIBLE_DEVICES+x}" ]] && command -v nvidia-smi >/dev/null; then
  # Chọn GPU đang dùng ít bộ nhớ nhất
  gpu=$(nvidia-smi --query-gpu=memory.used,index --format=csv,noheader,nounits | sort -n | head -1 | cut -d, -f2 | tr -d ' ' || true)
  [[ -n "$gpu" ]] && export CUDA_VISIBLE_DEVICES="$gpu"
fi

export UV_LINK_MODE="${UV_LINK_MODE:-copy}"
exec uv run uvicorn app.main:app --host "${HOST:-127.0.0.1}" --port "${PORT:-7860}"
