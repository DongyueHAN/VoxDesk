#!/bin/sh
set -eu

cd "$(dirname "$0")/.."
vox_app_python=${VOXDESK_APP_PYTHON:-../venv/bin/python}
vox_qwen_python=${VOXDESK_QWEN_PYTHON:-../qwen-clear-runtime/venv/bin/python}
vox_model=${VOXDESK_QWEN_MODEL:-../qwen-clear-runtime/model}
vox_tts_port=${VOXDESK_QWEN_PORT:-18836}
vox_http_port=${VOXDESK_HTTP_PORT:-18834}
vox_call_port=${VOXDESK_CALL_PORT:-18835}
vox_url="http://127.0.0.1:$vox_http_port"

# Reuse an already healthy local instance instead of starting a second one.
if [ "$#" -eq 0 ] &&
    curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:$vox_tts_port/health" 2>/dev/null | grep -q '"voice":"clear"' &&
    curl --noproxy '*' -fsS --max-time 2 "$vox_url/api/call/config" 2>/dev/null | grep -Eq '"port":[[:space:]]*'"$vox_call_port"'[[:space:]]*[}]' &&
    curl --noproxy '*' -fsS --max-time 2 "$vox_url/api/health" 2>/dev/null | grep -Eq '"tts_loaded":[[:space:]]*true'; then
    printf '清亮版已经在运行：%s/\n' "$vox_url"
    exit 0
fi
vox_reference="$PWD/static/voice-previews/qwen-clear.wav"
if [ ! -x "$vox_qwen_python" ] || [ ! -f "$vox_model/model.safetensors" ] || [ ! -f "$vox_reference" ]; then
    echo "缺少清亮版所需的 MLX 环境、Qwen3-TTS Base 权重或参考音频。" >&2
    exit 1
fi

export VOXDESK_DATA_DIR="${VOXDESK_DATA_DIR:-$PWD/data/clear-local}"
export VOXDESK_LLM="${VOXDESK_LLM:-echo}"
export VOXDESK_TTS=qwen-clear
export VOXDESK_QWEN_PORT="$vox_tts_port"

# 已有健康的清亮服务就复用（别克隆/别终端共享同一个 TTS），不重复加载 1.9G 权重，
# 也不把别人的服务挂在自己的 EXIT trap 上（父 shell 退出不会带走它）。
if curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:$vox_tts_port/health" 2>/dev/null | grep -q '"voice":"clear"'; then
    vox_tts_pid=""
else
    "$vox_qwen_python" -u scripts/qwen_clear_tts.py --model "$vox_model" \
        --reference "$vox_reference" --port "$vox_tts_port" &
    vox_tts_pid=$!
    trap 'kill "$vox_tts_pid" 2>/dev/null || true' EXIT
fi
trap 'exit 130' INT
trap 'exit 143' TERM

vox_remaining=90
while ! curl --noproxy '*' -fsS --max-time 1 "http://127.0.0.1:$vox_tts_port/health" >/dev/null 2>&1; do
    if { [ -n "$vox_tts_pid" ] && ! kill -0 "$vox_tts_pid" 2>/dev/null; } || [ "$vox_remaining" -le 0 ]; then
        echo "清亮音色服务未能启动。" >&2
        exit 1
    fi
    vox_remaining=$((vox_remaining - 1))
    sleep 1
done
"$vox_app_python" server.py --port "$vox_http_port" --call-port "$vox_call_port" "$@"
