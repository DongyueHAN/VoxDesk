"""TTS 引擎选择与 GSV 托管配置（B2，`docs/spec/tts-gsv.md`）。

`TTSConfig` 是「用哪个引擎、往哪连、用哪段参考音频、托管哪个独立运行时」的唯一
配置形状；`load_config()` 从 JSON 文件 + 环境变量装载它。

**配置源优先级**（高 → 低）：

1. 显式 `overrides`（代码注入，测试/脚本用）；
2. 环境变量（见 `ENV_OVERRIDES`，少量、运维用）；
3. JSON 文件（默认 `paths.TTS_CONFIG`，即 `data/tts_config.json`；不存在则跳过）；
4. 内置默认（默认引擎 `http`：M1 默认走 GSV 参考音色）。

JSON 的键 = dataclass 字段名，直接写：

    {"engine": "http",
     "ref_audio_path": "D:/voices/ref.wav",
     "prompt_text": "参考音频的逐字稿。",
     "timeout": 120.0}

JSON 解析失败、未知键、非法引擎值一律抛 `ValueError`（带文件路径/字段名）——**宁可
启动失败，也不静默换错引擎**：用户改了 `engine` 却发现还是旧音色是最坏的失败。

**钉死的 v5 权重**（spec）：`gsv_t2s_weights` = `s1v3.ckpt`、`gsv_vits_weights` =
`gsv-v5-pretrained/s2Gv5turbo.pth`（`v5dev` 时派生 `s2Gv5dev.pth`）；vocoder 没有
配置字段，由 GSV 服务端按 version 自动取。`gsv_yaml_text()` 生成服务端启动用的最小
custom YAML（B3 写入 `gsv_yaml_path`）——**该文件必须写在 VoxDesk 可写目录**（服务端
启动会重写它），绝不能指向模型目录里的出厂 yaml（GSV 调研笔记 §4.3）。

不负责的事（B3 托管票）：拉起进程 / 就绪探测 / 崩溃重启 / 预热降级。本模块只把
配置算出来，并回答"按当前配置引擎是否就绪"（`engine_ready()`）。
"""

from __future__ import annotations

import json
import os
from dataclasses import MISSING, dataclass, field, fields
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

if TYPE_CHECKING:  # 仅类型提示：运行期由 __init__.make_engine 延迟导入，避免循环
    from .engine import TTSEngine

# 三个后端，顺序即错误信息里的展示顺序（也是默认优先级直觉：GSV → Piper → SAPI）
ENGINES = ("http", "piper", "sapi")
DEFAULT_ENGINE = "http"

DEFAULT_HTTP_BASE_URL = "http://127.0.0.1:9880"
DEFAULT_TIMEOUT = 120.0  # 冷启动/首句可能很慢；仍须显式上限，防占死 _tts_lock
DEFAULT_FALLBACK_ENABLED = True  # http 不可用/未就绪时回落 SAPI（B3 降级包装）
# fragment_interval=0.0：服务端默认 0.3s 会给每段尾部追加静音，播报句间停顿变长
# （GSV 调研笔记 §8.1）。其余 GSV 采样参数用服务端默认值。
DEFAULT_EXTRA_PARAMS: dict[str, Any] = {"fragment_interval": 0.0}

# GPT-SoVITS v5 运行时（用户授权只读的模型根目录）
DEFAULT_GSV_ROOT = r"D:\Models\GPT-SoVITS-v5-20261006"
DEFAULT_GSV_PORT = 9880
DEFAULT_GSV_DEVICE = "cuda"
DEFAULT_GSV_IS_HALF = True
DEFAULT_GSV_VERSION = "v5turbo"
DEFAULT_GSV_AUTOSTART = True
DEFAULT_GSV_START_TIMEOUT = 120.0  # 冷启动实测 ~57-61s，留余量（GSV 笔记 §5.2）
DEFAULT_GSV_RESTART_LIMIT = 3  # 连续重启上限，防崩溃热循环（B3 消费）
GSV_VERSIONS = ("v5turbo", "v5dev")  # 写 "v5" 会 AssertionError（GSV 笔记 §4.2）

# 环境变量覆盖（少量）：变量名 → 字段名。值按字段类型强转。
ENV_OVERRIDES: dict[str, str] = {
    "VOXDESK_TTS_ENGINE": "engine",
    "VOXDESK_TTS_HTTP_BASE_URL": "http_base_url",
    "VOXDESK_TTS_REF_AUDIO": "ref_audio_path",
    "VOXDESK_TTS_PROMPT_TEXT": "prompt_text",
    "VOXDESK_TTS_TIMEOUT": "timeout",
}

_TRUE_STRINGS = frozenset({"1", "true", "yes", "on"})
_FALSE_STRINGS = frozenset({"0", "false", "no", "off"})


def _repo_root() -> Path:
    """本仓根目录（config.py 在 tts/src/voxdesk_tts/ 下，向上四级）。"""
    return Path(__file__).resolve().parents[3]


def _root_paths() -> Any | None:
    """仓根 `paths` 模块（server/voice_app 场景已在其 sys.path 上）；不在则为 None。"""
    try:
        import paths as root_paths
    except ImportError:  # tts 切片独立运行/被安装后没有仓根 paths
        return None
    return root_paths


def _data_dir() -> Path:
    root_paths = _root_paths()
    if root_paths is not None:
        return Path(root_paths.DATA_DIR)
    return _repo_root() / "data"


def _default_piper_model() -> str:
    root_paths = _root_paths()
    if root_paths is not None:
        return str(root_paths.PIPER_MODEL)
    return str(_repo_root() / "tts" / "models" / "zh_CN-huayan-medium.onnx")


def default_config_path() -> Path:
    """默认配置文件 = `paths.TTS_CONFIG`（`data/tts_config.json`）。"""
    root_paths = _root_paths()
    if root_paths is not None:
        return Path(root_paths.TTS_CONFIG)
    return _data_dir() / "tts_config.json"


def _default_gsv_yaml_path() -> str:
    root_paths = _root_paths()
    gsv_dir = Path(root_paths.GSV_DIR) if root_paths is not None else _data_dir() / "gsv"
    return str(gsv_dir / "tts_infer.yaml")


@dataclass
class TTSConfig:
    """TTS 全部可配置项（JSON 键 = 字段名；`describe()` 供诊断日志）。"""

    # ---- 引擎选择 ----
    engine: str = DEFAULT_ENGINE

    # ---- http：GPT-SoVITS api_v2（B1 HttpEngine）----
    http_base_url: str = DEFAULT_HTTP_BASE_URL
    ref_audio_path: str = ""  # 用户提供的 3~10s 参考音频（绝对路径）
    prompt_text: str = ""  # 参考音频逐字稿；v5 必填非空（GSV 笔记 §7）
    prompt_lang: str = "zh"
    text_lang: str = "zh"
    timeout: float = DEFAULT_TIMEOUT
    extra_params: dict[str, Any] = field(
        default_factory=lambda: dict(DEFAULT_EXTRA_PARAMS)
    )
    # http 引擎（含未就绪）默认回落 SAPI：GSV 挂掉/缺参考音频时对话与声音都不断。
    # 显式 false 才保留裸 HttpEngine（失败即无音，文字仍由 voice_app 保住）。
    fallback_enabled: bool = DEFAULT_FALLBACK_ENABLED

    # ---- piper / sapi：保留的既有后端 ----
    piper_model: str = ""  # 空 → 仓内默认模型（paths.PIPER_MODEL）
    piper_rate: int = 0
    sapi_voice: str | None = None
    sapi_rate: int = 0

    # ---- GPT-SoVITS 独立运行时托管（B3 supervisor 消费）----
    gsv_root: str = DEFAULT_GSV_ROOT
    gsv_runtime_python: str = ""  # 空 → <gsv_root>/runtime/python.exe
    gsv_api_script: str = ""  # 空 → <gsv_root>/api_v2.py
    gsv_port: int = DEFAULT_GSV_PORT
    gsv_device: str = DEFAULT_GSV_DEVICE
    gsv_is_half: bool = DEFAULT_GSV_IS_HALF
    gsv_version: str = DEFAULT_GSV_VERSION
    gsv_yaml_path: str = ""  # 空 → paths.GSV_DIR/tts_infer.yaml（必须是可写位置）
    gsv_autostart: bool = DEFAULT_GSV_AUTOSTART
    gsv_start_timeout: float = DEFAULT_GSV_START_TIMEOUT
    gsv_restart_limit: int = DEFAULT_GSV_RESTART_LIMIT
    gsv_t2s_weights: str = ""  # 空 → <gsv_root>/.../s1v3.ckpt
    gsv_vits_weights: str = ""  # 空 → <gsv_root>/.../s2Gv5turbo.pth（按 version 派生）
    gsv_bert_base_path: str = ""  # 空 → <gsv_root>/.../chinese-roberta-wwm-ext-large
    gsv_cnhuhbert_base_path: str = ""  # 空 → <gsv_root>/.../chinese-hubert-base

    def __post_init__(self) -> None:
        if self.engine not in ENGINES:
            raise ValueError(
                f"engine 必须是 {' / '.join(ENGINES)} 之一，实际：{self.engine!r}"
            )
        if self.gsv_version not in GSV_VERSIONS:
            raise ValueError(
                f"gsv_version 必须是 {' / '.join(GSV_VERSIONS)} 之一"
                f"（GSV 写 v5 会拒绝启动），实际：{self.gsv_version!r}"
            )
        if not self.gsv_root:
            raise ValueError("gsv_root 不能为空")
        # 防御共享可变默认值：调用方/配置数据里的 dict 不应被就地修改
        self.extra_params = dict(self.extra_params)
        if self.sapi_voice == "":
            self.sapi_voice = None

        root = Path(self.gsv_root)
        pretrained = root / "GPT_SoVITS" / "pretrained_models"
        if not self.piper_model:
            self.piper_model = _default_piper_model()
        if not self.gsv_runtime_python:
            self.gsv_runtime_python = str(root / "runtime" / "python.exe")
        if not self.gsv_api_script:
            self.gsv_api_script = str(root / "api_v2.py")
        if not self.gsv_yaml_path:
            self.gsv_yaml_path = _default_gsv_yaml_path()
        if not self.gsv_t2s_weights:
            self.gsv_t2s_weights = str(pretrained / "s1v3.ckpt")
        if not self.gsv_vits_weights:
            suffix = "s2Gv5dev.pth" if self.gsv_version == "v5dev" else "s2Gv5turbo.pth"
            self.gsv_vits_weights = str(pretrained / "gsv-v5-pretrained" / suffix)
        if not self.gsv_bert_base_path:
            self.gsv_bert_base_path = str(pretrained / "chinese-roberta-wwm-ext-large")
        if not self.gsv_cnhuhbert_base_path:
            self.gsv_cnhuhbert_base_path = str(pretrained / "chinese-hubert-base")

    # ---- 只读派生信息 ----

    @property
    def gsv_vocoder_weights(self) -> str:
        """v5 声码器权重（钉死 spec 第三个文件）。

        它不是 YAML 字段：GSV 服务端按 version 自动取该路径（GSV 笔记 §4.2）。
        这里只读派生出来供诊断/就绪检查用，不可配置、也不写进 `gsv_yaml_text()`。
        """
        return str(
            Path(self.gsv_root)
            / "GPT_SoVITS"
            / "pretrained_models"
            / "gsv-v5-pretrained"
            / "vocoder.pth"
        )

    def engine_ready(self) -> bool:
        """按配置判断引擎能否直接工作（不代表运行时就绪，B3 另做探测）。

        `http` 需要用户提供的 `ref_audio_path` 与 `prompt_text` 都非空；用户尚未
        提供参考音频时是**现状**，这里只返回 False，不抛异常——B3 据此降级。
        SAPI/Piper 是保留后端，配置层面恒就绪（模型加载由 warmup/首次 synth 负责）。
        """
        if self.engine == "http":
            return bool(self.ref_audio_path.strip()) and bool(self.prompt_text.strip())
        return True

    def describe(self) -> dict[str, Any]:
        """诊断/日志用的扁平视图（JSON 可序列化；B3 打印启动配置与降级原因）。"""
        return {
            "engine": self.engine,
            "ready": self.engine_ready(),
            "fallback_enabled": self.fallback_enabled,
            "http_base_url": self.http_base_url,
            "ref_audio_path": self.ref_audio_path,
            "prompt_text": self.prompt_text,
            "prompt_lang": self.prompt_lang,
            "text_lang": self.text_lang,
            "timeout": self.timeout,
            "extra_params": dict(self.extra_params),
            "piper_model": self.piper_model,
            "piper_rate": self.piper_rate,
            "sapi_voice": self.sapi_voice,
            "sapi_rate": self.sapi_rate,
            "gsv": {
                "root": self.gsv_root,
                "runtime_python": self.gsv_runtime_python,
                "api_script": self.gsv_api_script,
                "port": self.gsv_port,
                "device": self.gsv_device,
                "is_half": self.gsv_is_half,
                "version": self.gsv_version,
                "yaml_path": self.gsv_yaml_path,
                "autostart": self.gsv_autostart,
                "start_timeout": self.gsv_start_timeout,
                "restart_limit": self.gsv_restart_limit,
                "t2s_weights": self.gsv_t2s_weights,
                "vits_weights": self.gsv_vits_weights,
                "vocoder_weights": self.gsv_vocoder_weights,
                "bert_base_path": self.gsv_bert_base_path,
                "cnhuhbert_base_path": self.gsv_cnhuhbert_base_path,
            },
        }

    def gsv_yaml_text(self) -> str:
        """生成 GSV 启动用的最小 v5 custom YAML（B3 写入 `gsv_yaml_path`）。

        格式照 GSV 调研笔记 §4.3（已离线实测）：只认 `custom:` 段，四个路径字段必须
        是绝对路径（GSV 以模型根目录为基准解析相对路径），vocoder 不是 YAML 字段
        （服务端按 version 自动取）。Windows 反斜杠在引号 YAML 里是转义坑，统一
        输出正斜杠。
        """
        lines = [
            "custom:",
            f"  device: {self.gsv_device}",
            f"  is_half: {'true' if self.gsv_is_half else 'false'}",
            f"  version: {self.gsv_version}",
            f"  t2s_weights_path: {_absolute_posix('gsv_t2s_weights', self.gsv_t2s_weights)}",
            f"  vits_weights_path: {_absolute_posix('gsv_vits_weights', self.gsv_vits_weights)}",
            f"  bert_base_path: {_absolute_posix('gsv_bert_base_path', self.gsv_bert_base_path)}",
            f"  cnhuhbert_base_path: "
            f"{_absolute_posix('gsv_cnhuhbert_base_path', self.gsv_cnhuhbert_base_path)}",
        ]
        return "\n".join(lines) + "\n"

    # ---- 工厂 ----

    def make_engine(self, *, warmup: bool = False) -> TTSEngine:
        """按本配置造引擎（默认不加载模型，组合根时序：构造 != 加载）。"""
        return make_engine_from_config(self, warmup=warmup)


def make_engine_from_config(config: TTSConfig, *, warmup: bool = False) -> TTSEngine:
    """`TTSConfig` → `TTSEngine`（委托 `voxdesk_tts.make_engine` 单一分发点）。"""
    from . import make_engine  # 延迟导入：包 __init__ 先导入本模块，避免循环

    return make_engine(config.engine, config=config, warmup=warmup)


def load_config(
    path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> TTSConfig:
    """装载 TTS 配置；优先级：overrides > 环境变量 > JSON > 内置默认。

    `path=None` 时读 `paths.TTS_CONFIG`（`data/tts_config.json`）；文件不存在用
    内置默认（默认引擎 http）。`env={}` 可关掉环境变量（测试/导出配置用）。
    坏 JSON / 非对象 / 未知键 → `ValueError`（带路径/字段，不静默吞掉）。
    """
    source = Path(path) if path is not None else default_config_path()
    raw = _read_json_object(source)
    _validate_keys(raw, f"TTS 配置 {source}")

    env_map: Mapping[str, str] = os.environ if env is None else env
    values = dict(raw)
    for env_name, field_name in ENV_OVERRIDES.items():
        text = env_map.get(env_name)
        if text is not None and text != "":
            values[field_name] = text
    if overrides:
        unknown = sorted(set(overrides) - _field_names())
        if unknown:
            raise ValueError(f"未知的 TTS 配置项（overrides）：{unknown}")
        values.update(overrides)

    kwargs: dict[str, Any] = {}
    for item in fields(TTSConfig):
        has_factory = item.default_factory is not MISSING
        default = item.default_factory() if has_factory else item.default
        if item.name in values:
            kwargs[item.name] = _coerce_value(item.name, values[item.name], default)
    return TTSConfig(**kwargs)


# --------------------------------------------------------------------- 内部


def _field_names() -> set[str]:
    return {item.name for item in fields(TTSConfig)}


def _read_json_object(source: Path) -> dict[str, Any]:
    """读 JSON 对象；文件不存在返回 {}（默认配置就是"没有文件"）。"""
    try:
        text = source.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ValueError(f"无法读取 TTS 配置 {source}：{exc}") from exc
    try:
        data = json.loads(text or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"TTS 配置不是合法 JSON（{source}）：{exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"TTS 配置必须是 JSON 对象（{source}），实际：{type(data).__name__}")
    return data


def _validate_keys(data: Mapping[str, Any], label: str) -> None:
    unknown = sorted(set(data) - _field_names())
    if unknown:
        raise ValueError(f"{label} 包含未知项：{unknown}")


def _coerce_value(name: str, value: Any, default: Any) -> Any:
    """按字段默认值类型强转（环境变量是字符串，JSON 也可能写错类型）。

    布尔解析是**启动期配置口径**：只认显式 true/false 形态，非法值抛 ValueError
    （带字段名，fail-fast，不静默落回旧引擎）。与 `server._as_bool` 的 HTTP 宽进
    口径**有意不统一**（那边未知值回落 default、不报错，保持既有 API 兼容）；
    两个域错误策略不同，不强行共用。
    """
    if value is None:
        if default is None:  # sapi_voice：None 表示系统默认音色
            return None
        raise ValueError(f"配置项 {name} 不能为 null")
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            text = value.strip().lower()
            if text in _TRUE_STRINGS:
                return True
            if text in _FALSE_STRINGS:
                return False
        raise ValueError(f"配置项 {name} 必须是布尔值，实际：{value!r}")
    if isinstance(default, int):
        if isinstance(value, bool):
            raise ValueError(f"配置项 {name} 必须是整数，实际：{value!r}")
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"配置项 {name} 必须是整数，实际：{value!r}") from exc
    if isinstance(default, float):
        if isinstance(value, bool):
            raise ValueError(f"配置项 {name} 必须是数字，实际：{value!r}")
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"配置项 {name} 必须是数字，实际：{value!r}") from exc
    if isinstance(default, dict):
        if not isinstance(value, dict):
            raise ValueError(f"配置项 {name} 必须是 JSON 对象，实际：{value!r}")
        return dict(value)
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    raise ValueError(f"配置项 {name} 必须是字符串，实际：{value!r}")


def _absolute_posix(name: str, value: str) -> str:
    path = Path(value)
    if not path.is_absolute():
        raise ValueError(
            f"配置项 {name} 必须是绝对路径（GSV 以模型根目录解析相对路径）：{value!r}"
        )
    return path.as_posix()
