"""GSVSupervisor 契约测试（ticket B3，`docs/spec/tts-gsv.md`）。

托管器要扛住的事（票面「主程序拉起独立运行时、健康检查、崩溃重启、退出清理」）：

- 先探端口：**端口已占用** → 协议探测（`POST /tts {}` 期望
  `400 {"message":"ref_audio_path is required"}`）；健康则复用标记 `external`、不 spawn，
  不健康则 `failed` 且不 spawn（GSV 端口被占会白等一次完整模型加载才 exit 3，笔记 §6.2）；
- 端口未占用 → 先写可写目录里的托管 YAML，再 spawn 真命令形状，轮询 TCP 就绪，
  就绪后再做协议探测；超时/失败 → 杀掉进程、`failed`（**不抛异常**，调用方决定降级）；
- 崩溃重启：运行中进程退出 → 有限次退避重启，超限 `failed`；退出码 3（端口占用）
  → 不热循环；`start()` 前就崩 → 直接 `failed`；
- 日志：子进程 stdout/stderr 按 **GBK** `errors=replace` 解码（`-I` 下是 cp936，
  笔记 §6.3），保留截断 tail，读取线程不能阻塞主流程；
- `stop()` 幂等：terminate → wait → kill，Windows 无子进程残留（笔记 §6.2）；
- `status()` 可 JSON 序列化：state=disabled/starting/running/external/failed/stopped、
  pid、port、restarts、last_error、log_tail 截断。

测试用**假子进程**（`sys.executable -c`/临时脚本 + 端口 0 + 临时目录），不接真 GSV、
不加载模型；真机验证见 B3 报告。
"""

from __future__ import annotations

import ctypes
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for candidate in (str(ROOT), str(ROOT / "tts" / "src")):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from voxdesk_tts import GSVSupervisor, TTSConfig  # noqa: E402

READY_MESSAGE = "ref_audio_path is required"
GBK_LOG = b"\xd6\xd0\xce\xc4\xc8\xd5\xd6\xbe\n"  # “中文日志”的 GBK 字节（cp936 子进程）

# 所有假脚本共用：记录启动次数（验证"不 spawn"/"重启次数"）、解析 api_v2 的 -p/-c。
SCRIPT_PRELUDE = """\
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "spawns.txt"), "a", encoding="utf-8") as _f:
    _f.write("x")

ARGS = sys.argv[1:]


def arg(flag):
    return ARGS[ARGS.index(flag) + 1]
"""

READY_SCRIPT = """\
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

port = int(arg("-p"))


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        body = json.dumps({"message": "ref_audio_path is required"}).encode("utf-8")
        self.send_response(400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


print("fake gsv listening on %d" % port, flush=True)
ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
"""

READY_GBK_SCRIPT = (
    "sys.stdout.buffer.write(" + repr(GBK_LOG) + ")\n"
    "sys.stdout.buffer.flush()\n" + READY_SCRIPT
)

HANG_SCRIPT = """\
with open(os.path.join(HERE, "child.pid"), "w", encoding="utf-8") as handle:
    handle.write(str(os.getpid()))
time.sleep(120)
"""

CRASH_SCRIPT = """\
sys.stderr.write("fake gsv exploded\\n")
sys.stderr.flush()
raise SystemExit(1)
"""

# 先发布假服务（端口 bind、协议形状正确），0.4s 后以指定退出码退出。
SERVE_THEN_EXIT_TEMPLATE = """\
import threading

SERVER = ThreadingHTTPServer(("127.0.0.1", int(arg("-p"))), Handler)
threading.Thread(target=SERVER.serve_forever, daemon=True).start()
print("fake gsv up", flush=True)
time.sleep(0.4)
raise SystemExit({code})
"""

READY_BODY = READY_SCRIPT.split("print(", 1)[0]  # 只留导入 + Handler 定义
CRASH_AFTER_READY_SCRIPT = READY_BODY + SERVE_THEN_EXIT_TEMPLATE.format(code=1)
EXIT3_AFTER_READY_SCRIPT = READY_BODY + SERVE_THEN_EXIT_TEMPLATE.format(code=3)


# --------------------------------------------------------------------- 工具


def free_port() -> int:
    """取一个当前空闲的本地端口（随后由被托管脚本/TCP 监听占用）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def pid_alive(pid: int) -> bool:
    """Windows 上判断进程是否仍存活（不依赖 psutil；PROCESS_QUERY_LIMITED）。"""
    if sys.platform != "win32":  # pragma: no cover - 本仓只跑 Windows
        try:
            import os

            os.kill(pid, 0)
            return True
        except OSError:
            return False
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def wait_until(predicate, timeout: float = 8.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        pass


class FakeGsvService:
    """占住端口的可编程假 GSV（协议探测形状可配：健康 / 404 / 400 但消息不对）。"""

    def __init__(self, *, status: int = 400, message: str = READY_MESSAGE) -> None:
        self.requests: list[dict] = []
        self._status = status
        self._message = message
        self._server = QuietServer(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )

    @property
    def port(self) -> int:
        return self._server.server_port

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - stdlib 命名
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                try:
                    fake.requests.append(json.loads(raw.decode("utf-8") or "{}"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    fake.requests.append({})
                body = json.dumps({"message": fake._message}).encode("utf-8")
                self.send_response(fake._status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args) -> None:  # noqa: ANN002
                pass

        return Handler

    def __enter__(self) -> FakeGsvService:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


# --------------------------------------------------------------------- 基类


class SupervisorCase(unittest.TestCase):
    """每个用例：临时模型目录（cwd）+ 可写 data 目录 + 假脚本 + 可注入的托管器。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.model_dir = self.base / "model"
        self.model_dir.mkdir()
        self.data_dir = self.base / "data"
        self.scripts = self.base / "scripts"
        self.scripts.mkdir()

    def write_script(self, name: str, body: str) -> Path:
        path = self.scripts / name
        path.write_text(SCRIPT_PRELUDE + body, encoding="utf-8")
        return path

    def ready_script(self, name: str = "ready_api.py", body: str = READY_SCRIPT) -> Path:
        return self.write_script(name, body)

    def make_config(self, script: Path, **overrides) -> TTSConfig:
        kwargs: dict = dict(
            engine="http",
            ref_audio_path="D:/voices/ref.wav",
            prompt_text="参考音频的逐字稿。",
            gsv_root=str(self.model_dir),
            gsv_runtime_python=sys.executable,
            gsv_api_script=str(script),
            gsv_port=free_port(),
            gsv_yaml_path=str(self.data_dir / "gsv" / "tts_infer.yaml"),
            gsv_start_timeout=8.0,
        )
        kwargs.update(overrides)
        return TTSConfig(**kwargs)

    def make_supervisor(self, config: TTSConfig) -> GSVSupervisor:
        supervisor = GSVSupervisor(
            config,
            poll_interval=0.02,
            restart_backoff=0.05,
            tcp_timeout=0.2,
            protocol_timeout=1.0,
        )
        self.addCleanup(self._safe_stop, supervisor)
        return supervisor

    @staticmethod
    def _safe_stop(supervisor: GSVSupervisor) -> None:
        try:
            supervisor.stop()
        except Exception:  # noqa: BLE001 - 清理失败不掩盖用例结果
            pass

    def spawn_count(self) -> int:
        marker = self.scripts / "spawns.txt"
        if not marker.exists():
            return 0
        return len(marker.read_text(encoding="utf-8"))

    def child_pid(self) -> int | None:
        pid_file = self.scripts / "child.pid"
        if not pid_file.exists():
            return None
        try:
            return int(pid_file.read_text(encoding="utf-8").strip())
        except ValueError:
            return None


# --------------------------------------------------------------------- 用例


class StartAndStopTests(SupervisorCase):
    """拉起 → TCP/协议双就绪 → 运行状态 → stop 无残留。"""

    def test_start_spawns_ready_service_and_stop_kills_it(self) -> None:
        script = self.ready_script()
        config = self.make_config(script)
        supervisor = self.make_supervisor(config)

        self.assertEqual(supervisor.start(), "running")
        status = supervisor.status()
        self.assertEqual(status["state"], "running")
        self.assertIsInstance(status["pid"], int)
        self.assertEqual(status["restarts"], 0)
        self.assertIsNone(status["last_error"])
        self.assertEqual(status["port"], config.gsv_port)
        self.assertEqual(self.spawn_count(), 1)
        # 日志线程把子进程 stdout 收进 tail（不阻塞启动）
        self.assertTrue(
            wait_until(lambda: "fake gsv listening" in supervisor.status()["log_tail"])
        )
        # 托管 YAML 写在配置指定的可写目录（不是模型目录出厂 yaml）
        yaml_path = Path(config.gsv_yaml_path)
        self.assertTrue(yaml_path.is_file())
        self.assertIn("custom:", yaml_path.read_text(encoding="utf-8"))
        self.assertFalse(yaml_path.is_relative_to(self.model_dir))

        pid = status["pid"]
        supervisor.stop()
        self.assertEqual(supervisor.status()["state"], "stopped")
        self.assertIsNone(supervisor.status()["pid"])
        self.assertTrue(wait_until(lambda: not pid_alive(pid), timeout=5.0))
        self.assertEqual(self.spawn_count(), 1)  # 没有偷偷重启

    def test_start_is_idempotent_while_running(self) -> None:
        config = self.make_config(self.ready_script())
        supervisor = self.make_supervisor(config)
        self.assertEqual(supervisor.start(), "running")
        self.assertEqual(supervisor.start(), "running")
        self.assertEqual(self.spawn_count(), 1)

    def test_status_is_json_serializable_with_expected_keys(self) -> None:
        config = self.make_config(self.ready_script())
        supervisor = self.make_supervisor(config)
        supervisor.start()
        status = supervisor.status()
        json.dumps(status)  # /api/health 要能直接序列化
        self.assertTrue({"state", "pid", "port", "restarts", "last_error", "log_tail"} <= set(status))
        self.assertLessEqual(len(status["log_tail"]), 4000)  # 截断，不无限增长

    def test_stop_before_start_and_twice_is_noop(self) -> None:
        supervisor = self.make_supervisor(self.make_config(self.ready_script()))
        supervisor.stop()
        self.assertEqual(supervisor.status()["state"], "stopped")
        supervisor.stop()  # 幂等
        self.assertEqual(supervisor.status()["state"], "stopped")


class PortProbeTests(SupervisorCase):
    """启动前 TCP 探测：端口已占用时绝不 spawn。"""

    def test_healthy_external_service_is_reused(self) -> None:
        with FakeGsvService() as external:
            config = self.make_config(self.ready_script(), gsv_port=external.port)
            supervisor = self.make_supervisor(config)
            self.assertEqual(supervisor.start(), "external")
            status = supervisor.status()
            self.assertEqual(status["state"], "external")
            self.assertIsNone(status["pid"])
            self.assertEqual(self.spawn_count(), 0)  # 不 spawn
            self.assertGreaterEqual(len(external.requests), 1)  # 做了协议探测
            json.dumps(status)

            supervisor.stop()
            self.assertEqual(supervisor.status()["state"], "stopped")
            # 外部服务不是我们拉起的，stop 不能把它弄死（端口仍监听）
            with socket.create_connection(("127.0.0.1", external.port), timeout=2):
                pass

    def test_occupied_port_with_wrong_protocol_is_failed_without_spawn(self) -> None:
        cases = {
            "http-404": {"status": 404, "message": "Not Found"},
            "http-400-wrong-shape": {"status": 400, "message": "text is required"},
        }
        for name, kwargs in cases.items():
            with self.subTest(name=name):
                with FakeGsvService(**kwargs) as external:
                    config = self.make_config(self.ready_script(), gsv_port=external.port)
                    supervisor = self.make_supervisor(config)
                    self.assertEqual(supervisor.start(), "failed")
                    status = supervisor.status()
                    self.assertEqual(status["state"], "failed")
                    self.assertIn("端口", status["last_error"])
                    self.assertEqual(self.spawn_count(), 0)  # 不 spawn（防白等一次模型加载）
                    json.dumps(status)

    def test_plain_tcp_listener_without_http_is_failed_without_spawn(self) -> None:
        port = free_port()
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", port))
        listener.listen(5)
        self.addCleanup(listener.close)
        config = self.make_config(self.ready_script(), gsv_port=port)
        supervisor = self.make_supervisor(config)
        self.assertEqual(supervisor.start(), "failed")
        self.assertIn("端口", supervisor.status()["last_error"])
        self.assertEqual(self.spawn_count(), 0)


class StartupFailureTests(SupervisorCase):
    """spawn 后失败路径：不 bind 超时、启动即崩，都要杀干净、不反复重启。"""

    def test_start_timeout_kills_child_and_marks_failed(self) -> None:
        config = self.make_config(self.write_script("hang_api.py", HANG_SCRIPT))
        config.gsv_start_timeout = 0.8
        supervisor = self.make_supervisor(config)

        start = time.perf_counter()
        self.assertEqual(supervisor.start(), "failed")
        self.assertLess(time.perf_counter() - start, 10.0)
        status = supervisor.status()
        self.assertEqual(status["state"], "failed")
        self.assertIn("超时", status["last_error"])
        child = self.child_pid()
        self.assertIsNotNone(child)
        self.assertTrue(wait_until(lambda: not pid_alive(child), timeout=5.0))
        self.assertEqual(self.spawn_count(), 1)

    def test_immediate_crash_fails_without_hot_loop(self) -> None:
        config = self.make_config(self.write_script("crash_api.py", CRASH_SCRIPT))
        supervisor = self.make_supervisor(config)

        self.assertEqual(supervisor.start(), "failed")
        status = supervisor.status()
        self.assertEqual(status["state"], "failed")
        self.assertIn("早期退出", status["last_error"])
        self.assertEqual(self.spawn_count(), 1)  # 只拉一次，不热循环
        self.assertTrue(
            wait_until(lambda: "exploded" in supervisor.status()["log_tail"]),
            "stderr 也应进 log_tail",
        )


class CrashRestartTests(SupervisorCase):
    """运行中崩溃：有限次退避重启，超限 failed。"""

    def test_crashes_restart_until_limit_then_failed(self) -> None:
        config = self.make_config(
            self.write_script("crash_after_ready.py", CRASH_AFTER_READY_SCRIPT),
            gsv_restart_limit=2,
        )
        supervisor = self.make_supervisor(config)

        self.assertEqual(supervisor.start(), "running")
        self.assertTrue(
            wait_until(
                lambda: supervisor.status()["state"] == "failed", timeout=15.0
            ),
            supervisor.status(),
        )
        status = supervisor.status()
        self.assertEqual(status["restarts"], 2)
        self.assertIn("重启", status["last_error"])
        self.assertEqual(self.spawn_count(), 3)  # 首次 + 2 次重启
        supervisor.stop()  # failed 后 stop 仍幂等
        self.assertEqual(supervisor.status()["state"], "stopped")

    def test_exit_code_3_is_port_conflict_not_hot_loop(self) -> None:
        config = self.make_config(
            self.write_script("exit3_api.py", EXIT3_AFTER_READY_SCRIPT)
        )
        supervisor = self.make_supervisor(config)
        self.assertEqual(supervisor.start(), "running")
        self.assertTrue(
            wait_until(
                lambda: supervisor.status()["state"] == "failed", timeout=10.0
            ),
            supervisor.status(),
        )
        status = supervisor.status()
        self.assertEqual(status["restarts"], 0)  # exit 3 不重启
        self.assertIn("端口", status["last_error"])
        self.assertEqual(self.spawn_count(), 1)


class LogAndDisabledTests(SupervisorCase):
    def test_gbk_log_bytes_decode_without_crash(self) -> None:
        config = self.make_config(
            self.ready_script("ready_gbk_api.py", READY_GBK_SCRIPT)
        )
        supervisor = self.make_supervisor(config)
        self.assertEqual(supervisor.start(), "running")
        self.assertTrue(
            wait_until(lambda: "中文日志" in supervisor.status()["log_tail"]),
            supervisor.status()["log_tail"],
        )

    def test_disabled_when_not_ready_or_autostart_off_or_non_http(self) -> None:
        cases = {
            "not-ready": (
                dict(ref_audio_path="", prompt_text=""),
                "参考音频",
            ),
            "autostart-off": (dict(gsv_autostart=False), "autostart"),
            "non-http": (dict(engine="sapi"), "http"),
        }
        for name, (overrides, expected) in cases.items():
            with self.subTest(name=name):
                config = self.make_config(self.ready_script(), **overrides)
                supervisor = self.make_supervisor(config)
                self.assertEqual(supervisor.start(), "disabled")
                status = supervisor.status()
                self.assertEqual(status["state"], "disabled")
                self.assertIn(expected, status["last_error"])
                self.assertIsNone(status["pid"])
                self.assertEqual(self.spawn_count(), 0)


if __name__ == "__main__":
    unittest.main()
