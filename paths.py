"""运行时路径：所有资源都在本仓库内；外部只作为密钥的兜底读取。

模型已按计划复制到：
    audio/models/sherpa-onnx-streaming-paraformer-bilingual-zh-en
    audio/models/silero_vad.onnx
    tts/models/zh_CN-huayan-medium.onnx

不再通过 D:\\VoxDesk 的源码运行；D:\\VoxDesk\\demo\\.env 只作为 key 的兜底来源。
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
AUDIO_SRC = ROOT / "audio" / "src"
TTS_SRC = ROOT / "tts" / "src"

ASR_MODEL_DIR = ROOT / "audio" / "models" / "sherpa-onnx-streaming-paraformer-bilingual-zh-en"
VAD_MODEL = ROOT / "audio" / "models" / "silero_vad.onnx"
PIPER_MODEL = ROOT / "tts" / "models" / "zh_CN-huayan-medium.onnx"

# 隔离 DSH 测试态（VOXDESK_DSH_TEST=1）：状态落 .scratch/dsh，不碰仓库 data/，
# 也不读日用 .env 兜底。与 dsh-integration 的 paths 语义一致。
_DSH_TEST = os.environ.get("VOXDESK_DSH_TEST") == "1"
_STATE = ROOT / ".scratch" / "dsh" if _DSH_TEST else ROOT
DATA_DIR = _STATE / "data"
CHATS_DIR = DATA_DIR / "chats"
ARCHIVE_DIR = DATA_DIR / "archive"
KB_INDEX_DIR = DATA_DIR / "kb"
MEMORY_DIR = DATA_DIR / "memory"
SKILLS_DIR = DATA_DIR / "skills"  # A7：技能库（用户 Markdown 文件；索引常驻、正文按需）
EVENTS_DB = DATA_DIR / "events.db"  # A1：事件日志（SQLite，单文件 CQRS）
TTS_CONFIG = DATA_DIR / "tts_config.json"  # B2：三个 TTS 后端由它选择（gitignored）
DEPLOY_CONFIG = DATA_DIR / "deploy.json"  # D1：受控演示配置（缺失=演示模式关闭；gitignored）
GSV_DIR = DATA_DIR / "gsv"  # GPT-SoVITS 托管产物：tts_infer.yaml（服务端启动会重写）
OUT_DIR = ROOT / "out"

ENV_FILES = [] if _DSH_TEST else [ROOT / ".env", Path(r"D:\VoxDesk\demo\.env")]


def ensure_dirs() -> None:
    for path in (
        DATA_DIR,
        CHATS_DIR,
        ARCHIVE_DIR,
        KB_INDEX_DIR,
        MEMORY_DIR,
        SKILLS_DIR,
        GSV_DIR,
        OUT_DIR,
    ):
        path.mkdir(parents=True, exist_ok=True)


def install_sys_path() -> None:
    """让 server 可以直接 import 本仓库内的 audio / tts 源码。"""
    import sys

    for path in (str(TTS_SRC), str(AUDIO_SRC), str(ROOT)):
        if path not in sys.path:
            sys.path.insert(0, path)
