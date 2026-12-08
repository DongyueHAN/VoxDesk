"""TTS 配置与引擎选择测试（ticket B2，`docs/spec/tts-gsv.md`）。

钉住的契约（B2 票面 + 共享笔记）：

- 配置源优先级：显式 `overrides` > 环境变量 > JSON 文件 > 内置默认；
- 默认引擎 `http`（M1 默认走 GSV 参考音色），地址默认 `127.0.0.1:9880`；
- GSV v5 权重钉死绝对路径：GPT `s1v3.ckpt`、SoVITS `s2Gv5turbo.pth`
  （`v5dev` 时自动换 `s2Gv5dev.pth`，也可显式配）；`gsv_yaml_text()` 生成
  最小 v5 custom YAML（绝对路径、`version` / `device` / `is_half`，vocoder 不写）；
- 托管 YAML 落在 VoxDesk 可写目录（`paths.GSV_DIR`），绝不指向模型目录出厂 yaml
  （服务端启动会重写它，见 GSV 调研笔记 §4.3）；
- 改配置即可在 http / piper / sapi 三后端间切换；构造不加载模型、不发网络请求；
- 坏 JSON / 未知键 / 非法引擎 → 清晰 `ValueError`，**不静默用错引擎**；
- http 缺参考音频或逐字稿时 `engine_ready()` 为 False 且不抛异常（B3 据此降级）。

不接真 GSV、不加载 Piper 模型、不发网络请求。真音色未验证（缺用户参考音频）。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

import paths  # noqa: E402
from voxdesk_tts import (  # noqa: E402
    FallbackTTSEngine,
    HttpEngine,
    PiperEngine,
    SapiEngine,
    TTSConfig,
    load_config,
    make_engine,
    make_engine_from_config,
)

GSV_ROOT = Path(r"D:\Models\GPT-SoVITS-v5-20261006")
PINNED_T2S = GSV_ROOT / "GPT_SoVITS" / "pretrained_models" / "s1v3.ckpt"
PINNED_VITS = (
    GSV_ROOT / "GPT_SoVITS" / "pretrained_models" / "gsv-v5-pretrained" / "s2Gv5turbo.pth"
)
PINNED_VOCODER = (
    GSV_ROOT / "GPT_SoVITS" / "pretrained_models" / "gsv-v5-pretrained" / "vocoder.pth"
)

REF_AUDIO = "D:/voices/我的参考音频.wav"  # 只作配置字符串，测试不读盘
PROMPT_TEXT = "参考音频里逐字说出的那句话。"
AUDIO_URL = "http://127.0.0.1:9911"


def write_config(base: Path, data: object) -> Path:
    """把 JSON 配置写进临时目录，返回路径。"""
    path = base / "tts_config.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def custom_yaml_fields(text: str) -> dict[str, str]:
    """解析 gsv_yaml_text() 的固定形状：单层 `custom:` + 缩进 key: value。

    这是**结构**校验（不依赖 PyYAML）；真正的 yaml.safe_load 校验见
    `GsvYamlTests.test_yaml_text_parses_with_pyyaml`（缺依赖时跳过）。
    """
    lines = text.splitlines()
    if not lines or lines[0] != "custom:":
        raise AssertionError(f"YAML 必须以 custom: 开头：{text!r}")
    fields: dict[str, str] = {}
    for line in lines[1:]:
        key, separator, value = line.strip().partition(": ")
        if not separator:
            raise AssertionError(f"不是 key: value 行：{line!r}")
        fields[key] = value
    return fields


class ConfigDefaultsTests(unittest.TestCase):
    """内置默认值：M1 默认走 GSV 参考音色，权重钉死 v5。"""

    def load_defaults(self) -> TTSConfig:
        with tempfile.TemporaryDirectory() as tmp:
            return load_config(Path(tmp) / "missing.json", env={})

    def test_default_engine_is_http_with_gsv_defaults(self) -> None:
        cfg = self.load_defaults()
        self.assertEqual(cfg.engine, "http")
        self.assertEqual(cfg.http_base_url, "http://127.0.0.1:9880")
        self.assertEqual(cfg.prompt_lang, "zh")
        self.assertEqual(cfg.text_lang, "zh")
        self.assertEqual(cfg.timeout, 120.0)
        self.assertEqual(cfg.extra_params, {"fragment_interval": 0.0})
        # 用户尚未提供参考音频：默认空串（engine_ready=False，不抛异常）
        self.assertEqual(cfg.ref_audio_path, "")
        self.assertEqual(cfg.prompt_text, "")

    @unittest.skipUnless(sys.platform == "win32", "权重钉的是 Windows 绝对路径（Mac 移植跳过）")
    def test_v5_weights_are_pinned_absolute_paths(self) -> None:
        cfg = self.load_defaults()
        self.assertEqual(cfg.gsv_version, "v5turbo")
        self.assertEqual(Path(cfg.gsv_root), GSV_ROOT)
        self.assertEqual(Path(cfg.gsv_t2s_weights), PINNED_T2S)
        self.assertEqual(Path(cfg.gsv_vits_weights), PINNED_VITS)
        self.assertEqual(Path(cfg.gsv_vocoder_weights), PINNED_VOCODER)
        self.assertTrue(Path(cfg.gsv_t2s_weights).is_absolute())
        self.assertTrue(Path(cfg.gsv_vits_weights).is_absolute())
        self.assertTrue(Path(cfg.gsv_vocoder_weights).is_absolute())
        self.assertEqual(Path(cfg.gsv_vits_weights).name, "s2Gv5turbo.pth")

    def test_gsv_hosting_defaults(self) -> None:
        cfg = self.load_defaults()
        self.assertEqual(Path(cfg.gsv_runtime_python), GSV_ROOT / "runtime" / "python.exe")
        self.assertEqual(Path(cfg.gsv_api_script), GSV_ROOT / "api_v2.py")
        self.assertEqual(cfg.gsv_port, 9880)
        self.assertEqual(cfg.gsv_device, "cuda")
        self.assertTrue(cfg.gsv_is_half)
        self.assertTrue(cfg.gsv_autostart)
        self.assertEqual(cfg.gsv_start_timeout, 120.0)
        self.assertEqual(cfg.gsv_restart_limit, 3)
        # 托管 YAML 必须在 VoxDesk 可写目录：服务端启动会重写它，
        # 绝不能指向模型目录里的出厂 yaml（GSV 笔记 §4.3）。
        self.assertEqual(Path(cfg.gsv_yaml_path), paths.GSV_DIR / "tts_infer.yaml")
        self.assertFalse(Path(cfg.gsv_yaml_path).is_relative_to(GSV_ROOT))

    def test_piper_and_sapi_defaults_keep_legacy_backends(self) -> None:
        cfg = self.load_defaults()
        self.assertEqual(Path(cfg.piper_model), paths.PIPER_MODEL)
        self.assertEqual(cfg.piper_rate, 0)
        self.assertIsNone(cfg.sapi_voice)
        self.assertEqual(cfg.sapi_rate, 0)

    def test_fallback_enabled_defaults_true_and_json_can_disable(self) -> None:
        # B3：http 引擎默认包降级（SAPI 顶住）；显式关闭才保留裸引擎
        self.assertTrue(self.load_defaults().fallback_enabled)
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(Path(tmp), {"fallback_enabled": False})
            self.assertFalse(load_config(path, env={}).fallback_enabled)


class ConfigSourceTests(unittest.TestCase):
    """配置源与优先级：显式 overrides > 环境变量 > JSON > 内置默认。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_json_overrides_defaults(self) -> None:
        path = write_config(
            self.base,
            {
                "engine": "piper",
                "piper_rate": 3,
                "piper_model": "D:/models/other.onnx",
                "http_base_url": "http://127.0.0.1:9999",
                "timeout": 7.5,
                "extra_params": {"fragment_interval": 0.05, "speed_factor": 1.1},
            },
        )
        cfg = load_config(path, env={})
        self.assertEqual(cfg.engine, "piper")
        self.assertEqual(cfg.piper_rate, 3)
        self.assertEqual(Path(cfg.piper_model), Path("D:/models/other.onnx"))
        self.assertEqual(cfg.http_base_url, "http://127.0.0.1:9999")
        self.assertEqual(cfg.timeout, 7.5)
        self.assertEqual(
            cfg.extra_params, {"fragment_interval": 0.05, "speed_factor": 1.1}
        )

    def test_environment_overrides_json(self) -> None:
        path = write_config(self.base, {"engine": "piper", "timeout": 30.0})
        env = {
            "VOXDESK_TTS_ENGINE": "sapi",
            "VOXDESK_TTS_HTTP_BASE_URL": "http://127.0.0.1:9998",
            "VOXDESK_TTS_REF_AUDIO": REF_AUDIO,
            "VOXDESK_TTS_PROMPT_TEXT": PROMPT_TEXT,
            "VOXDESK_TTS_TIMEOUT": "2.5",
        }
        cfg = load_config(path, env=env)
        self.assertEqual(cfg.engine, "sapi")  # env 覆盖 JSON
        self.assertEqual(cfg.timeout, 2.5)  # 字符串按字段类型强转
        self.assertEqual(cfg.http_base_url, "http://127.0.0.1:9998")
        self.assertEqual(cfg.ref_audio_path, REF_AUDIO)
        self.assertEqual(cfg.prompt_text, PROMPT_TEXT)

    def test_explicit_overrides_win_over_environment_and_json(self) -> None:
        path = write_config(self.base, {"engine": "piper", "timeout": 30.0})
        cfg = load_config(
            path,
            env={"VOXDESK_TTS_ENGINE": "sapi", "VOXDESK_TTS_TIMEOUT": "9"},
            overrides={"engine": "http", "timeout": 3.0},
        )
        self.assertEqual(cfg.engine, "http")
        self.assertEqual(cfg.timeout, 3.0)

    def test_missing_file_uses_builtin_defaults(self) -> None:
        cfg = load_config(self.base / "no-such.json", env={})
        self.assertEqual(cfg.engine, "http")

    def test_default_path_is_paths_tts_config(self) -> None:
        config_path = write_config(self.base, {"engine": "sapi", "sapi_voice": "Huihui"})
        with mock.patch.object(paths, "TTS_CONFIG", config_path):
            cfg = load_config(env={})
        self.assertEqual(cfg.engine, "sapi")
        self.assertEqual(cfg.sapi_voice, "Huihui")

    def test_bad_json_raises_clear_error(self) -> None:
        path = self.base / "broken.json"
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ValueError) as caught:
            load_config(path, env={})
        message = str(caught.exception)
        self.assertIn("JSON", message)
        self.assertIn("broken.json", message)  # 报错带路径，能定位

    def test_non_object_json_raises(self) -> None:
        path = self.base / "list.json"
        path.write_text("[1, 2, 3]", encoding="utf-8")
        with self.assertRaises(ValueError):
            load_config(path, env={})

    def test_unknown_key_raises(self) -> None:
        # 拼错键名不能静默忽略（否则改了 ref_audio 还是旧音色）
        path = write_config(self.base, {"ref_audio": REF_AUDIO})
        with self.assertRaises(ValueError) as caught:
            load_config(path, env={})
        self.assertIn("ref_audio", str(caught.exception))

    def test_invalid_engine_lists_three_options(self) -> None:
        path = write_config(self.base, {"engine": "cosyvoice"})
        with self.assertRaises(ValueError) as caught:
            load_config(path, env={})
        message = str(caught.exception)
        for option in ("http", "piper", "sapi"):
            self.assertIn(option, message)

    def test_invalid_field_type_raises(self) -> None:
        path = write_config(self.base, {"timeout": "fast"})
        with self.assertRaises(ValueError):
            load_config(path, env={})

    def test_extra_params_must_be_object(self) -> None:
        path = write_config(self.base, {"extra_params": [1, 2]})
        with self.assertRaises(ValueError):
            load_config(path, env={})


class FactorySwitchTests(unittest.TestCase):
    """改配置即可在 http / piper / sapi 之间切换；构造不加载模型、不发请求。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_switching_engine_by_config_only(self) -> None:
        # 票面验收：改配置就在三后端间切换（这里用 JSON → load_config → 工厂）。
        cases = {"http": HttpEngine, "piper": PiperEngine, "sapi": SapiEngine}
        for name, expected in cases.items():
            with self.subTest(engine=name):
                path = write_config(self.base, {"engine": name})
                cfg = load_config(path, env={})
                self.assertIsInstance(cfg.make_engine(), expected)

    def test_http_engine_built_with_config_values_and_no_request(self) -> None:
        cfg = TTSConfig(
            engine="http",
            http_base_url=AUDIO_URL,
            ref_audio_path=REF_AUDIO,
            prompt_text=PROMPT_TEXT,
            prompt_lang="all_zh",
            text_lang="all_zh",
            timeout=9.5,
            extra_params={"fragment_interval": 0.0, "speed_factor": 1.1},
        )
        engine = cfg.make_engine()
        self.assertIsInstance(engine, HttpEngine)
        self.assertEqual(engine.base_url, AUDIO_URL)
        self.assertEqual(engine.ref_audio_path, REF_AUDIO)
        self.assertEqual(engine.prompt_text, PROMPT_TEXT)
        self.assertEqual(engine.prompt_lang, "all_zh")
        self.assertEqual(engine.text_lang, "all_zh")
        self.assertEqual(engine.timeout, 9.5)
        self.assertEqual(engine.extra_params["speed_factor"], 1.1)
        self.assertFalse(engine.loaded)  # 构造不发请求（B3 才做就绪探测）
        self.assertIn(AUDIO_URL, engine.signature)
        self.assertIn(REF_AUDIO, engine.signature)

    def test_make_engine_http_branch_accepts_explicit_params(self) -> None:
        engine = make_engine(
            "http",
            base_url=AUDIO_URL,
            ref_audio_path=REF_AUDIO,
            prompt_text=PROMPT_TEXT,
            timeout=3.0,
            extra_params={"fragment_interval": 0.0},
        )
        self.assertIsInstance(engine, HttpEngine)
        self.assertEqual(engine.base_url, AUDIO_URL)
        self.assertEqual(engine.ref_audio_path, REF_AUDIO)
        self.assertEqual(engine.prompt_text, PROMPT_TEXT)
        self.assertEqual(engine.timeout, 3.0)

    def test_make_engine_http_branch_uses_config_values(self) -> None:
        cfg = TTSConfig(
            engine="http",
            http_base_url=AUDIO_URL,
            ref_audio_path=REF_AUDIO,
            prompt_text=PROMPT_TEXT,
        )
        engine = make_engine("http", config=cfg)
        self.assertIsInstance(engine, HttpEngine)
        self.assertEqual(engine.base_url, AUDIO_URL)

    def test_make_engine_from_config_constructs_chosen_engine(self) -> None:
        cfg = TTSConfig(engine="sapi", sapi_voice="Huihui", sapi_rate=-1)
        engine = make_engine_from_config(cfg)
        self.assertIsInstance(engine, SapiEngine)
        self.assertEqual(engine.voice, "Huihui")
        self.assertEqual(engine.rate, -1)

    def test_piper_branch_constructs_without_loading_model(self) -> None:
        model = self.base / "not-downloaded.onnx"  # 刻意不存在：构造不能加载
        cfg = TTSConfig(engine="piper", piper_model=str(model), piper_rate=2)
        engine = cfg.make_engine()
        self.assertIsInstance(engine, PiperEngine)
        self.assertEqual(engine.model_path, model)
        self.assertEqual(engine.rate, 2)
        self.assertFalse(engine.loaded)  # warmup=False：不加载

    def test_sapi_branch_uses_configured_voice_and_rate(self) -> None:
        cfg = TTSConfig(engine="sapi", sapi_voice="Huihui", sapi_rate=-2)
        engine = cfg.make_engine()
        self.assertIsInstance(engine, SapiEngine)
        self.assertEqual(engine.voice, "Huihui")
        self.assertEqual(engine.rate, -2)

    def test_legacy_calls_still_work(self) -> None:
        # B2 前脚本/调用方的形状：make_engine("piper", model=..., warmup=False)
        model = self.base / "legacy.onnx"
        piper = make_engine("piper", model=str(model), rate=1, warmup=False)
        self.assertIsInstance(piper, PiperEngine)
        self.assertEqual(piper.model_path, model)
        self.assertEqual(piper.rate, 1)
        self.assertFalse(piper.loaded)

        sapi = make_engine("sapi", voice="Huihui", rate=2)
        self.assertIsInstance(sapi, SapiEngine)
        self.assertEqual(sapi.voice, "Huihui")
        self.assertEqual(sapi.rate, 2)

    def test_unknown_engine_lists_three_options(self) -> None:
        with self.assertRaises(ValueError) as caught:
            make_engine("cosyvoice")
        message = str(caught.exception)
        for option in ("http", "piper", "sapi"):
            self.assertIn(option, message)


class EngineReadyTests(unittest.TestCase):
    """engine_ready()：缺用户参考音频时 False（不抛异常，B3 据此降级）。"""

    def test_http_not_ready_without_reference_audio_or_prompt(self) -> None:
        self.assertFalse(TTSConfig(engine="http").engine_ready())
        self.assertFalse(
            TTSConfig(engine="http", ref_audio_path=REF_AUDIO).engine_ready()
        )
        self.assertFalse(
            TTSConfig(engine="http", prompt_text=PROMPT_TEXT).engine_ready()
        )

    def test_http_ready_when_reference_and_prompt_configured(self) -> None:
        cfg = TTSConfig(
            engine="http", ref_audio_path=REF_AUDIO, prompt_text=PROMPT_TEXT
        )
        self.assertTrue(cfg.engine_ready())  # 只查配置齐全，不查文件存在

    def test_sapi_and_piper_are_ready_by_config(self) -> None:
        self.assertTrue(TTSConfig(engine="sapi").engine_ready())
        self.assertTrue(TTSConfig(engine="piper").engine_ready())

    def test_describe_is_json_serializable_and_identifies_engine(self) -> None:
        cfg = TTSConfig(
            engine="http",
            http_base_url=AUDIO_URL,
            ref_audio_path=REF_AUDIO,
            prompt_text=PROMPT_TEXT,
        )
        described = cfg.describe()
        json.dumps(described)  # 供 B3 打日志/健康面，必须可序列化
        self.assertEqual(described["engine"], "http")
        self.assertTrue(described["ready"])
        self.assertTrue(described["fallback_enabled"])  # B3：降级包装开关进诊断
        self.assertIn(AUDIO_URL, described["http_base_url"])
        self.assertEqual(described["gsv"]["version"], "v5turbo")
        self.assertEqual(Path(described["gsv"]["t2s_weights"]), PINNED_T2S)
        self.assertEqual(Path(described["gsv"]["vocoder_weights"]), PINNED_VOCODER)


@unittest.skipUnless(sys.platform == "win32", "GSV yaml 钉的是 Windows 绝对路径（Mac 移植跳过）")
class GsvYamlTests(unittest.TestCase):
    """gsv_yaml_text()：最小 v5 custom YAML（B3 写入 data/gsv/tts_infer.yaml）。"""

    def defaults(self) -> TTSConfig:
        with tempfile.TemporaryDirectory() as tmp:
            return load_config(Path(tmp) / "missing.json", env={})

    def test_yaml_text_contains_pinned_v5_custom_config(self) -> None:
        text = self.defaults().gsv_yaml_text()
        fields = custom_yaml_fields(text)
        self.assertEqual(fields["version"], "v5turbo")
        self.assertEqual(fields["device"], "cuda")
        self.assertEqual(fields["is_half"], "true")
        self.assertEqual(Path(fields["t2s_weights_path"]), PINNED_T2S)
        self.assertEqual(Path(fields["vits_weights_path"]), PINNED_VITS)
        self.assertEqual(
            Path(fields["bert_base_path"]),
            GSV_ROOT
            / "GPT_SoVITS"
            / "pretrained_models"
            / "chinese-roberta-wwm-ext-large",
        )
        self.assertEqual(
            Path(fields["cnhuhbert_base_path"]),
            GSV_ROOT / "GPT_SoVITS" / "pretrained_models" / "chinese-hubert-base",
        )
        # 四个权重/模型字段都是绝对路径；Windows 反斜杠会被 YAML 当转义坑，
        # 统一输出正斜杠形式（GSV 笔记 §4.3 已验证）。
        for key in (
            "t2s_weights_path",
            "vits_weights_path",
            "bert_base_path",
            "cnhuhbert_base_path",
        ):
            self.assertTrue(Path(fields[key]).is_absolute(), key)
        self.assertNotIn("\\", text)
        # vocoder 没有配置字段：v5 由服务按 version 自动取（GSV 笔记 §4.2）
        self.assertNotIn("vocoder", text)

    def test_yaml_text_parses_with_pyyaml(self) -> None:
        try:
            import yaml  # noqa: F401 - 共享 venv 未装 PyYAML 时跳过
        except ImportError:
            self.skipTest("PyYAML 未安装（共享 venv 无此依赖）；已用 GSV runtime 手工验证")
        parsed = yaml.safe_load(self.defaults().gsv_yaml_text())
        self.assertEqual(set(parsed), {"custom"})
        custom = parsed["custom"]
        self.assertEqual(custom["version"], "v5turbo")
        self.assertTrue(custom["is_half"])
        self.assertEqual(Path(custom["t2s_weights_path"]), PINNED_T2S)
        self.assertEqual(Path(custom["vits_weights_path"]), PINNED_VITS)

    def test_v5dev_alternate_weights_are_configurable(self) -> None:
        cfg = TTSConfig(gsv_version="v5dev")
        self.assertEqual(Path(cfg.gsv_vits_weights).name, "s2Gv5dev.pth")
        fields = custom_yaml_fields(cfg.gsv_yaml_text())
        self.assertEqual(fields["version"], "v5dev")
        self.assertEqual(Path(fields["vits_weights_path"]).name, "s2Gv5dev.pth")
        # 显式配置优先于按版本派生的默认
        custom = TTSConfig(
            gsv_version="v5dev", gsv_vits_weights="X:/weights/custom-s2.pth"
        )
        self.assertEqual(Path(custom.gsv_vits_weights), Path("X:/weights/custom-s2.pth"))

    def test_invalid_version_raises(self) -> None:
        # GSV 写 version: v5 会 AssertionError 起不来（笔记 §0/§4.2），提前拦截
        with self.assertRaises(ValueError) as caught:
            TTSConfig(gsv_version="v5")
        self.assertIn("v5turbo", str(caught.exception))
        self.assertIn("v5dev", str(caught.exception))

    def test_relative_weight_path_is_rejected(self) -> None:
        # 相对路径会按模型根目录解析（GSV 笔记 §4.1）→ 必须写绝对路径
        cfg = TTSConfig(gsv_t2s_weights="pretrained_models/s1v3.ckpt")
        with self.assertRaises(ValueError) as caught:
            cfg.gsv_yaml_text()
        self.assertIn("绝对路径", str(caught.exception))

    def test_yaml_path_is_configurable(self) -> None:
        cfg = TTSConfig(gsv_yaml_path="D:/VoxDesk/data/gsv/custom.yaml")
        self.assertEqual(Path(cfg.gsv_yaml_path), Path("D:/VoxDesk/data/gsv/custom.yaml"))


class CompositionRootTests(unittest.TestCase):
    """`server.app()` 组合根按配置构造引擎（不加载模型、不发网络请求）。

    组合根同时注入 A1 的事件库（SQLite）：测试把事件库/会话目录指到临时目录，
    避免污染仓内 data/，用完 `app.events().close()` 释放连接。
    """

    def test_app_builds_http_engine_from_injected_config(self) -> None:
        import server

        cfg = TTSConfig(
            engine="http",
            http_base_url=AUDIO_URL,
            ref_audio_path=REF_AUDIO,
            prompt_text=PROMPT_TEXT,
            timeout=8.0,
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with mock.patch.object(server, "APP", None), mock.patch.object(
                server, "load_config", return_value=cfg
            ) as loader, mock.patch.object(
                server.paths, "EVENTS_DB", base / "events.db"
            ), mock.patch.object(
                server.paths, "CHATS_DIR", base / "chats"
            ), mock.patch.object(server.paths, "ARCHIVE_DIR", base / "archive"):
                app = server.app()
                # 默认读 data/tts_config.json（paths.TTS_CONFIG）
                loader.assert_called_once_with(server.paths.TTS_CONFIG)
            app.events().close()
        engine = app.tts()
        # B3 契约变更：http 引擎默认包 FallbackTTSEngine（配置齐全 → 不降级）。
        # 配置 → 引擎的映射仍钉在 primary 上（B2 的断言保持原意）。
        self.assertIsInstance(engine, FallbackTTSEngine)
        self.assertFalse(engine.degraded)
        primary = engine.primary
        self.assertIsInstance(primary, HttpEngine)
        self.assertEqual(primary.base_url, AUDIO_URL)
        self.assertEqual(primary.ref_audio_path, REF_AUDIO)
        self.assertEqual(primary.prompt_text, PROMPT_TEXT)
        self.assertEqual(primary.timeout, 8.0)
        self.assertFalse(app.status()["tts_loaded"])  # 构造 ≠ 加载/就绪
        self.assertEqual(app.status()["tts_engine"], "http")  # 活跃引擎（B3）

    def test_app_reads_engine_from_json_config_file(self) -> None:
        import server

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            config_path = write_config(
                base, {"engine": "sapi", "sapi_voice": "Huihui", "sapi_rate": -1}
            )
            with mock.patch.object(server, "APP", None), mock.patch.object(
                server.paths, "TTS_CONFIG", config_path
            ), mock.patch.object(
                server.paths, "EVENTS_DB", base / "events.db"
            ), mock.patch.object(
                server.paths, "CHATS_DIR", base / "chats"
            ), mock.patch.object(server.paths, "ARCHIVE_DIR", base / "archive"):
                app = server.app()
            app.events().close()
        engine = app.tts()
        self.assertIsInstance(engine, SapiEngine)
        self.assertEqual(engine.voice, "Huihui")
        self.assertEqual(engine.rate, -1)

    def test_app_defaults_to_http_when_config_missing(self) -> None:
        import server

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            missing = base / "no-such-tts_config.json"
            with mock.patch.object(server, "APP", None), mock.patch.object(
                server.paths, "TTS_CONFIG", missing
            ), mock.patch.object(
                server.paths, "EVENTS_DB", base / "events.db"
            ), mock.patch.object(
                server.paths, "CHATS_DIR", base / "chats"
            ), mock.patch.object(server.paths, "ARCHIVE_DIR", base / "archive"):
                app = server.app()
            app.events().close()
        engine = app.tts()
        # 默认配置缺参考音频 → B3 包装器初始降级到系统音色（HTTP 仍配置好可查）
        self.assertIsInstance(engine, FallbackTTSEngine)
        self.assertTrue(engine.degraded)
        self.assertIn("参考音频", engine.fallback_reason or "")
        self.assertIsInstance(engine.primary, HttpEngine)
        self.assertEqual(engine.primary.base_url, "http://127.0.0.1:9880")
        self.assertFalse(engine.primary.loaded)
        self.assertEqual(app.status()["tts_engine"], "sapi")  # 活跃引擎 = fallback
        self.assertTrue(app.status()["tts_degraded"])


class PathsConstantsTests(unittest.TestCase):
    def test_paths_exposes_config_and_writable_gsv_dir(self) -> None:
        self.assertEqual(paths.TTS_CONFIG, paths.DATA_DIR / "tts_config.json")
        self.assertEqual(paths.GSV_DIR, paths.DATA_DIR / "gsv")


if __name__ == "__main__":
    unittest.main()
