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
VAD_URL=https://raw.githubusercontent.com/snakers4/silero-vad/v5.1.2/src/silero_vad/data/silero_vad.onnx

# 网络自适应：hf-mirror 的大文件走 xet CDN、github 直连在部分网络不可达。
# 探测本机常见代理端口；探到就只给下载步骤挂代理（不改全局 git/系统配置）。
PROXY=""
for p in 7890 1087 8118 10809; do
    if [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 -x "http://127.0.0.1:$p" https://api.github.com/ 2>/dev/null)" = 200 ]; then
        PROXY="http://127.0.0.1:$p"
        break
    fi
done
if [ -n "$PROXY" ]; then
    printf '[网] 检测到本地代理 %s，下载走代理\n' "$PROXY"
    export HF_ENDPOINT=${HF_ENDPOINT:-https://huggingface.co}
else
    export HF_ENDPOINT=${HF_ENDPOINT:-https://hf-mirror.com}
fi
dl() { # dl <url> <out> [max-time]
    if [ -n "$PROXY" ]; then
        curl -fL --retry 2 --max-time "${3:-300}" -x "$PROXY" -o "$2" "$1"
    else
        curl -fL --retry 2 --max-time "${3:-300}" -o "$2" "$1"
    fi
}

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
        if [ -n "$PROXY" ]; then export HTTPS_PROXY="$PROXY" HTTP_PROXY="$PROXY"; fi
        "$QWEN_PY" -c "from huggingface_hub import snapshot_download; snapshot_download('$HF_REPO', local_dir='$MODEL')"
    fi
fi

# 4) ASR / VAD 模型（gitignore 不入库）。默认 hf-mirror（国内可达），
#    ASR 回落 sherpa-onnx release，VAD 回落 Silero v5.1.2（github 直连或被墙时用代理）。
ASR_HF=https://hf-mirror.com/csukuangfj/sherpa-onnx-streaming-paraformer-bilingual-zh-en/resolve/main
VAD_HF=https://hf-mirror.com/onnx-community/silero-vad/resolve/main/onnx/model.onnx
if [ ! -d "$ASR_DIR" ]; then
    note "ASR 模型：$ASR_DIR"
    if [ "$CHECK" = 0 ]; then
        mkdir -p "$ASR_DIR"
        if ! { dl "$ASR_HF/encoder.int8.onnx" "$ASR_DIR/encoder.int8.onnx" 300 &&
               dl "$ASR_HF/decoder.int8.onnx" "$ASR_DIR/decoder.int8.onnx" 300 &&
               dl "$ASR_HF/tokens.txt" "$ASR_DIR/tokens.txt" 60; }; then
            dl "$ASR_URL" /tmp/vox_asr.tar.bz2 600
            tar -xjf /tmp/vox_asr.tar.bz2 -C audio/models
        fi
    fi
fi
if [ ! -f "$VAD" ]; then
    note "VAD 模型：$VAD"
    if [ "$CHECK" = 0 ]; then
        mkdir -p audio/models
        if ! dl "$VAD_HF" "$VAD" 120; then
            dl "$VAD_URL" "$VAD" 120
        fi
    fi
fi

if [ "$CHECK" = 1 ]; then
    if [ "$missing" = 0 ]; then echo '[齐] 克隆自举检查通过：运行依赖都在。'; fi
    exit "$missing"
fi

exec sh scripts/start-clear-local.sh "$@"
