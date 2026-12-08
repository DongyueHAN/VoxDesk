#!/bin/sh
# 克隆后自举：补齐「不入库」的运行依赖，然后启动清亮版，体验与作者本机一致。
#   sh scripts/bootstrap_clone.sh            补齐缺的并启动
#   sh scripts/bootstrap_clone.sh --check    只检查缺什么，不下载不启动
# 不入库的东西：venv、Qwen3-TTS 权重(1.9G)、ASR/VAD 模型、密钥。
# 密钥永远不走这里：启动后在网页「API 密钥」填，或用 DEEPSEEK_API_KEY 环境变量。
set -eu
cd "$(dirname "$0")/.."
SIB=$(cd .. && pwd)
APP_PY=${VOXDESK_APP_PYTHON:-$SIB/venv/bin/python}
QWEN_PY=${VOXDESK_QWEN_PYTHON:-$SIB/qwen-clear-runtime/venv/bin/python}
MODEL=${VOXDESK_QWEN_MODEL:-$SIB/qwen-clear-runtime/model}
ASR_DIR=audio/models/sherpa-onnx-streaming-paraformer-bilingual-zh-en
VAD=audio/models/silero_vad.onnx
HF_REPO=mlx-community/Qwen3-TTS-12Hz-1.7B-Base-8bit
ASR_URL=https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-paraformer-bilingual-zh-en.tar.bz2
VAD_URL=https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx
export HF_ENDPOINT=${HF_ENDPOINT:-https://hf-mirror.com}

CHECK=0
if [ "${1:-}" = "--check" ]; then CHECK=1; shift; fi
missing=0
note() {
    if [ "$CHECK" = 1 ]; then printf '[缺] %s\n' "$1"; missing=1;
    else printf '[补] %s\n' "$1"; fi
}

# 1) 主应用 venv（websockets/numpy/sherpa-onnx 等）
if [ ! -x "$APP_PY" ]; then
    note "app venv：$APP_PY"
    if [ "$CHECK" = 0 ]; then
        python3 -m venv "$SIB/venv"
        "$SIB/venv/bin/python" -m pip install -r requirements.txt
    fi
fi

# 2) 清亮音色 MLX venv（仅 Apple Silicon；其它平台见 README 回落说明）
if [ ! -x "$QWEN_PY" ]; then
    note "MLX venv：$QWEN_PY"
    if [ "$CHECK" = 0 ]; then
        python3 -m venv "$SIB/qwen-clear-runtime/venv"
        "$SIB/qwen-clear-runtime/venv/bin/python" -m pip install -r scripts/qwen-clear-requirements.txt
    fi
fi

# 3) Qwen3-TTS Base 8bit 权重（音色克隆的底模；参考音频 qwen-clear.wav 已入库）
if [ ! -f "$MODEL/model.safetensors" ]; then
    note "Qwen3-TTS 权重：$MODEL（约 1.9G，来自 $HF_REPO）"
    if [ "$CHECK" = 0 ]; then
        "$QWEN_PY" -c "from huggingface_hub import snapshot_download; snapshot_download('$HF_REPO', local_dir='$MODEL')"
    fi
fi

# 4) ASR / VAD 模型（gitignore 不入库）
if [ ! -d "$ASR_DIR" ]; then
    note "ASR 模型：$ASR_DIR"
    if [ "$CHECK" = 0 ]; then
        mkdir -p audio/models
        curl -fL --retry 3 -o /tmp/vox_asr.tar.bz2 "$ASR_URL"
        tar -xjf /tmp/vox_asr.tar.bz2 -C audio/models
    fi
fi
if [ ! -f "$VAD" ]; then
    note "VAD 模型：$VAD"
    if [ "$CHECK" = 0 ]; then
        mkdir -p audio/models
        curl -fL --retry 3 -o "$VAD" "$VAD_URL"
    fi
fi

if [ "$CHECK" = 1 ]; then
    if [ "$missing" = 0 ]; then echo '[齐] 克隆自举检查通过：运行依赖都在。'; fi
    exit "$missing"
fi

exec sh scripts/start-clear-local.sh "$@"
