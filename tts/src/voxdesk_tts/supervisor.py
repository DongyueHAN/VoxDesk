"""GSVSupervisor：托管 GPT-SoVITS 独立运行时的进程生命周期（B3）。

GPT-SoVITS 自带 CPython 3.12 + torch，与本仓 3.11 不通，只能以本地 HTTP 服务
接入（`api_v2.py`，`docs/spec/tts-gsv.md`）。本模块负责**进程**：拉起、就绪探测、
崩溃重启、退出清理；**不负责**降级策略（`fallback.py`）与组合根接线（`server.py`）。

就绪判定（GSV 调研笔记 §0/§2.3）：

1. 启动前先 TCP 探测目标端口——**GSV 要加载完模型才 bind**，若端口已被占用，
   直接 spawn 会白等一次完整模型加载（冷启动 ~60s）再拿到退出码 3（笔记 §6.2）。
   所以占用时只做协议探测：健康（`POST /tts {}` → `400 {"message":
   "ref_audio_path is required"}`，零推理）→ 复用为 `external`；不健康 → `failed`。
2. 未占用 → 先把 `config.gsv_yaml_text()` 写进 `config.gsv_yaml_path`
   （**VoxDesk 可写目录**，服务端启动会重写它；绝不写模型目录出厂 yaml），
   再 spawn `runtime\\python.exe -I api_v2.py -a 127.0.0.1 -p <port> -c <abs yaml>`。
3. spawn 后轮询 TCP connect（不是固定 sleep）：端口 listen 即模型已加载；
   就绪后再做一次协议探测确认 `/tts` 路由在。
4. 失败（超时 / 早期退出 / 协议不符）→ 杀进程、标记 `failed`，**不抛异常**：
   调用方（组合根）据此降级到 SAPI。

日志：`-I` 隐含 `-E`，子进程 stdout/stderr 是 **GBK/cp936**（笔记 §6.3）；
读取线程按 `gbk errors="replace"` 解码，只保留截断的 tail 供诊断，不阻塞主流程。

崩溃重启：运行中进程退出 → 若未主动 stop 且重启次数 < `config.gsv_restart_limit`
→ 按 1s、2s… 退避重启；超限 `failed`（防崩溃热循环）。退出码 3 = 端口占用：
先查端口（可能已有别的 GSV 在跑）再决定，不盲目重启。

停止：`stop()` 幂等——`terminate()` → `wait(5s)` → `kill()` 兜底。Windows 下
TerminateProcess 即进程退出，GSV 运行期没有子进程（笔记 §6.2），无需额外清理；
另注册 `atexit` 兜底，不让孤儿进程活过 VoxDesk。
"""

from __future__ import annotations

import atexit
import collections
import json
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.client import HTTPException
from pathlib import Path
from typing import Any, Deque

from .config import TTSConfig

# 状态机（`status()["state"]` 的取值）：未启用 / 启动中 / 运行中 / 复用外部服务 /
# 失败 / 已停止。只有 running/external 算「可用」。
STATE_DISABLED = "disabled"
STATE_STARTING = "starting"
STATE_RUNNING = "running"
STATE_EXTERNAL = "external"
STATE_FAILED = "failed"
STATE_STOPPED = "stopped"

# 协议探测期望的 400 形状（api_v2 `check_params` 的第一条校验，零推理）
READY_PROBE_MESSAGE = "ref_audio_path is required"

LOG_TAIL_LIMIT = 4000  # status()["log_tail"] 的最大字符数（防 /api/health 膨胀）
LOG_LINES = 200  # 内存里最多保留的日志行数（读取线程持续消费，不无限涨）


class GSVSupervisor:
    """托管一个 GPT-SoVITS `api_v2.py` 进程；构造不发请求、不 spawn。"""

    def __init__(
        self,
        config: TTSConfig,
        *,
        poll_interval: float = 0.5,
        restart_backoff: float = 1.0,
        tcp_timeout: float = 0.3,
        protocol_timeout: float = 2.0,
        host: str = "127.0.0.1",
    ) -> None:
        """`config` 是唯一配置来源；其余参数只给测试调小用，生产走默认。

        就绪轮询间隔默认 0.5s（笔记 §5.2）；`restart_backoff` 是第一次重启前的
        退避秒数，之后按次数线性增长（1s、2s…）；`tcp_timeout`/`protocol_timeout`
        是探测超时——探测必须有超时：GSV 推理时阻塞事件循环，探测会超时（笔记 §2.3）。
        """
        self.config = config
        self.host = host
        self.poll_interval = float(poll_interval)
        self.restart_backoff = float(restart_backoff)
        self.tcp_timeout = float(tcp_timeout)
        self.protocol_timeout = float(protocol_timeout)

        self._lock = threading.RLock()
        self._state = STATE_DISABLED
        self._proc: subprocess.Popen[bytes] | None = None
        self._monitor: threading.Thread | None = None
        self._readers: list[threading.Thread] = []
        self._stop_event = threading.Event()
        self._stopping = False
        self._restarts = 0
        self._last_error: str | None = None
        self._log: Deque[str] = collections.deque(maxlen=LOG_LINES)

        # 兜底清理：main() 会显式 stop()，这里保证异常退出也不留孤儿。
        atexit.register(self.stop)

    # ------------------------------------------------------------------ 只读

    @property
    def port(self) -> int:
        return int(self.config.gsv_port)

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    def status(self) -> dict[str, Any]:
        """可 JSON 序列化的状态快照（`/api/health` 的 `tts_service`，只读）。"""
        with self._lock:
            proc = self._proc
            pid = proc.pid if proc is not None and proc.poll() is None else None
            return {
                "state": self._state,
                "pid": pid,
                "port": self.port,
                "restarts": self._restarts,
                "last_error": self._last_error,
                "log_tail": "\n".join(self._log)[-LOG_TAIL_LIMIT:],
            }

    # ------------------------------------------------------------------ 生命周期

    def start(self) -> str:
        """启动/复用/降级，返回最终状态字符串；任何失败都不抛异常。

        可重复调用：运行中/启动中/已复用外部服务时直接返回当前状态（幂等）；
        `disabled` / `failed` / `stopped` 后允许重试。
        """
        with self._lock:
            if self._state in (STATE_RUNNING, STATE_EXTERNAL, STATE_STARTING):
                return self._state
            reason = self._not_startable_reason()
            if reason is not None:
                self._state = STATE_DISABLED
                self._last_error = reason
                self._append_log(f"[supervisor] {reason}")
                return self._state
            self._stopping = False
            self._stop_event.clear()
            self._state = STATE_STARTING
            self._last_error = None

        if self._port_open():
            healthy, detail = self._protocol_probe()
            with self._lock:
                if healthy:
                    self._state = STATE_EXTERNAL
                    self._last_error = None
                    self._append_log("[supervisor] 端口已有可用 GSV 服务，复用为外部服务")
                else:
                    self._state = STATE_FAILED
                    self._last_error = (
                        f"端口 {self.port} 已被占用，但不是可用的 GSV 服务：{detail}"
                    )
                    self._append_log(f"[supervisor] {self._last_error}")
                return self._state

        try:
            self._write_yaml()
        except (OSError, ValueError) as exc:
            return self._fail(f"写入 GSV 配置失败（{self.config.gsv_yaml_path}）：{exc}")
        return self._launch()

    def stop(self) -> None:
        """幂等停止：terminate → wait(5s) → kill；之后 status 为 `stopped`。"""
        with self._lock:
            self._stopping = True
            self._stop_event.set()
            proc = self._proc
            monitor = self._monitor
            self._proc = None
            self._monitor = None
        if proc is not None:
            self._terminate(proc)
        if (
            monitor is not None
            and monitor.is_alive()
            and monitor is not threading.current_thread()
        ):
            monitor.join(timeout=5.0)
        self._join_readers(timeout=1.0)
        with self._lock:
            self._readers = []
            self._state = STATE_STOPPED

    # ------------------------------------------------------------------ 内部：启动

    def _not_startable_reason(self) -> str | None:
        """不满足托管前提时返回原因（`start()` 直接 `disabled`）。"""
        if self.config.engine != "http":
            return f"当前引擎 {self.config.engine!r} 不是 http，不需要托管 GSV"
        if not self.config.gsv_autostart:
            return "gsv_autostart=false：不托管 GSV（使用外部已有服务或降级）"
        if not self.config.engine_ready():
            return "缺少参考音频或逐字稿（自检未就绪），不拉起 GSV"
        return None

    def _write_yaml(self) -> None:
        """把最小 v5 custom YAML 写进配置的可写路径（父目录自动建）。

        GSV 启动后会把它改写成完整多版本结构；**绝不能**指向模型目录的出厂
        文件（笔记 §4.2/§4.3）。写失败向上抛，由 `start()` 标 failed。
        """
        path = Path(self.config.gsv_yaml_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.config.gsv_yaml_text(), encoding="utf-8")
        self._append_log(f"[supervisor] 托管 YAML：{path}")

    def _launch(self) -> str:
        """spawn + 就绪探测 + 协议探测；成功启动监控线程，失败杀进程标 failed。"""
        with self._lock:
            self._state = STATE_STARTING
        try:
            proc = self._spawn()
        except (OSError, ValueError) as exc:
            return self._fail(f"无法启动 GSV 运行时：{exc}")

        with self._lock:
            self._proc = proc
        self._start_readers(proc)

        ready, reason = self._wait_ready(proc)
        if not ready:
            self._terminate(proc)
            return self._fail(reason or "启动失败")

        healthy, detail = self._protocol_probe()
        if not healthy:
            self._terminate(proc)
            return self._fail(f"服务已监听端口，但协议探测失败：{detail}")

        with self._lock:
            self._state = STATE_RUNNING
            self._last_error = None
            monitor = threading.Thread(
                target=self._watch, args=(proc,), name="gsv-monitor", daemon=True
            )
            self._monitor = monitor
        monitor.start()
        self._append_log("[supervisor] GSV 就绪")
        return STATE_RUNNING

    def _spawn(self) -> subprocess.Popen[bytes]:
        runtime = Path(self.config.gsv_runtime_python)
        script = Path(self.config.gsv_api_script)
        if not runtime.is_file():
            raise FileNotFoundError(f"GSV 运行时不存在：{runtime}")
        if not script.is_file():
            raise FileNotFoundError(f"GSV 启动脚本不存在：{script}")
        command = [
            str(runtime),
            "-I",  # 隔离模式：与 GSV 事实笔记 §5.1 的启动命令一致
            str(script),
            "-a",
            self.host,
            "-p",
            str(self.port),
            "-c",
            str(self.config.gsv_yaml_path),
        ]
        self._append_log("[supervisor] 启动：" + " ".join(command))
        return subprocess.Popen(
            command,
            cwd=str(self.config.gsv_root),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def _wait_ready(self, proc: subprocess.Popen[bytes]) -> tuple[bool, str | None]:
        """轮询 TCP connect 直到端口 listen（GSV bind 是加载完模型的最后一步）。"""
        timeout = float(self.config.gsv_start_timeout)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._stop_event.is_set():
                return False, "托管器已停止"
            code = proc.poll()
            if code is not None:
                return False, f"进程早期退出（exit {code}）"
            if self._port_open():
                return True, None
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(self.poll_interval, remaining))
        return False, f"等待就绪超时（{timeout:g}s，端口 {self.port} 未监听）"

    # ------------------------------------------------------------------ 内部：崩溃重启

    def _watch(self, proc: subprocess.Popen[bytes]) -> None:
        """监控线程：进程退出（非主动停止）时进入重启/失败处理。"""
        code: int | None = None
        while not self._stop_event.wait(self.poll_interval):
            code = proc.poll()
            if code is not None:
                break
        if code is None or self._stopping or self._stop_event.is_set():
            return
        with self._lock:
            if self._proc is not proc:
                return
            self._proc = None
        self._handle_exit(code)

    def _handle_exit(self, code: int) -> None:
        self._append_log(f"[supervisor] 子进程退出（exit {code}）")
        if code == 3:
            # 端口占用：GSV 加载完模型后 bind 失败才退出 3（笔记 §6.2），先查端口。
            self._handle_port_conflict_after_exit()
            return
        with self._lock:
            if self._state != STATE_RUNNING:
                return
            if self._restarts >= int(self.config.gsv_restart_limit):
                message = f"GSV 连续崩溃 {self._restarts} 次，停止重启（最近 exit {code}）"
                self._state = STATE_FAILED
                self._last_error = message
                self._append_log(f"[supervisor] {message}")
                return
            self._restarts += 1
            restarts = self._restarts
        delay = self.restart_backoff * restarts
        self._append_log(f"[supervisor] {delay:g}s 后进行第 {restarts} 次重启")
        if self._stop_event.wait(delay):
            return
        self._launch()

    def _handle_port_conflict_after_exit(self) -> None:
        if self._port_open():
            healthy, detail = self._protocol_probe()
            with self._lock:
                if healthy:
                    self._state = STATE_EXTERNAL
                    self._last_error = None
                    self._append_log(
                        "[supervisor] 端口已被其他 GSV 服务占用，切换为复用外部服务"
                    )
                    return
                self._state = STATE_FAILED
                self._last_error = (
                    f"GSV 退出码 3（端口 {self.port} 被占用），"
                    f"且占用者不是可用的 GSV 服务：{detail}"
                )
                self._append_log(f"[supervisor] {self._last_error}")
            return
        with self._lock:
            self._state = STATE_FAILED
            self._last_error = (
                f"GSV 退出码 3（端口 {self.port} 被占用），退出后端口已释放；"
                "可能是并发绑定冲突"
            )
            self._append_log(f"[supervisor] {self._last_error}")

    def _fail(self, message: str) -> str:
        """终止态：默认 `failed`；若已被主动 stop 则保持 `stopped` 语义。"""
        with self._lock:
            self._proc = None
            if self._stop_event.is_set():
                self._state = STATE_STOPPED
            else:
                self._state = STATE_FAILED
            self._last_error = message
            self._append_log(f"[supervisor] {message}")
            return self._state

    # ------------------------------------------------------------------ 内部：探测

    def _port_open(self) -> bool:
        try:
            with socket.create_connection(
                (self.host, self.port), timeout=self.tcp_timeout
            ):
                return True
        except OSError:
            return False

    def _protocol_probe(self) -> tuple[bool, str | None]:
        """零推理协议探测：`POST /tts {}` 期望 `400 {"message":"ref_audio_path is required"}`。

        这条证明「服务在 + `/tts` 路由在 + JSON 解析在」，不触发任何模型前向
        （GET `/` 只是 404，占位服务也能 404，不能当健康检查，笔记 §0/§2.3）。
        """
        url = f"http://{self.host}:{self.port}/tts"
        request = urllib.request.Request(
            url,
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        # GSV 是本机服务：显式绕过系统代理（同 HttpEngine）
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=self.protocol_timeout) as response:
                return False, f"POST /tts 返回 HTTP {response.status}（期望 400 参数校验错误）"
        except urllib.error.HTTPError as exc:
            if exc.code != 400:
                return False, f"POST /tts 返回 HTTP {exc.code}（期望 400）"
            try:
                payload = json.loads(exc.read().decode("utf-8", errors="replace"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return False, "POST /tts 的 400 响应不是 JSON"
            message = payload.get("message") if isinstance(payload, dict) else None
            if message == READY_PROBE_MESSAGE:
                return True, None
            return False, f"POST /tts 的 400 响应形状不是 GSV：{str(payload)[:160]}"
        except (urllib.error.URLError, HTTPException, TimeoutError, OSError) as exc:
            return False, f"协议探测失败：{exc}"

    # ------------------------------------------------------------------ 内部：日志

    def _start_readers(self, proc: subprocess.Popen[bytes]) -> None:
        readers: list[threading.Thread] = []
        for stream, name in ((proc.stdout, "gsv-out"), (proc.stderr, "gsv-err")):
            if stream is None:
                continue
            thread = threading.Thread(
                target=self._read_stream, args=(stream,), name=name, daemon=True
            )
            thread.start()
            readers.append(thread)
        with self._lock:
            self._readers = readers

    def _read_stream(self, stream: Any) -> None:
        """子进程输出按 GBK 解码（`-I` 下是 cp936，笔记 §6.3）；坏字节替换不崩。"""
        try:
            for raw in iter(stream.readline, b""):
                line = raw.decode("gbk", errors="replace").rstrip("\r\n")
                if line:
                    self._append_log(line)
        except (ValueError, OSError):
            pass
        finally:
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def _append_log(self, line: str) -> None:
        self._log.append(str(line))

    # ------------------------------------------------------------------ 内部：终止

    def _terminate(self, proc: subprocess.Popen[bytes]) -> None:
        """terminate → wait(5s) → kill 兜底；Windows 无子进程需清理（笔记 §6.2）。"""
        try:
            if proc.poll() is None:
                proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass
        self._join_readers(timeout=1.0)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass

    def _join_readers(self, timeout: float) -> None:
        for thread in list(self._readers):
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=timeout)

    def __repr__(self) -> str:
        return (
            f"GSVSupervisor(state={self.state!r}, port={self.port}, "
            f"restarts={self._restarts})"
        )
