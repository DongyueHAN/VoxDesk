"""通话页 WebSocket 服务：同进程第二个监听（默认 `127.0.0.1:8801`）。

为什么是 WebSocket 而不是 HTTP 长轮询：
- 上行要连续推 20ms PCM 帧（50 帧/秒）；
- 下行要**随时被打断**——打断是"立刻停止发新音频"，不是"取消一个请求"。
`API.md` 里 HTTP 侧是 HTTP/1.0（无 keep-alive、无 chunked），长轮询会把
打断做成请求取消，语义和延迟都更难保证。

为什么同进程、独立端口：
- 唯一组合根是 `server.app()`（ARCHITECTURE §5），ASR/TTS 模型常驻 288MB 起，
  第二个进程等于再加载一份；
- 不碰 8800 的 HTTP/1.0 契约：通话链路是独立监听、独立协议，只共享
  `VoiceApp` 及其 provider。

并发：**同一时刻只允许一通电话**（`_call_lock`）。单人使用下，两通电话会
在 `_tts_lock` 上互相排队，语义上更糟的是两路音频交错——直接拒绝更诚实。
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
from pathlib import Path
from urllib.parse import urlsplit
import threading

import call_session

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8801

ALLOWED_ORIGINS = frozenset(
    {
        "http://127.0.0.1:8800",
        "http://localhost:8800",
    }
)

_call_lock = threading.Lock()


def _capture_build():
    # Fingerprint the actual capture, endpoint and protocol sources. Works without .git.
    root = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for name in ("call_ws.py", "call_session.py", "call_endpoint.py", "auto_turn.py",
                 "turn_policy.py", "turn_scorer.py", "providers.py",
                 "static/call.js", "static/call-capture.js", "static/turn-worklet.js",
                 "static/turn-resampler.js"):
        digest.update(name.encode())
        digest.update((root / name).read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()



def _local_capture_peer(conn):
    """Allow local test telemetry only, even on an explicitly LAN-bound server."""
    try:
        origin = conn.request.headers.get("Origin")
        if origin and urlsplit(origin).hostname not in {"localhost", "127.0.0.1", "::1"}:
            return False
        peer = ipaddress.ip_address(conn.remote_address[0])
        return bool(peer.is_loopback or getattr(peer, "ipv4_mapped", None)
                    and peer.ipv4_mapped.is_loopback)
    except (AttributeError, IndexError, TypeError, ValueError):
        return False


def start(app, *, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, origins=None):
    """启动通话监听（守护线程），返回 websockets 的 Server 对象。

    端口被占用会直接抛 `OSError`——静默降级会让演示时"点了没反应"。
    """
    from websockets.sync.server import serve  # noqa: PLC0415 - 只有打电话才需要

    allowed = frozenset(origins) if origins else ALLOWED_ORIGINS

    def handler(conn) -> None:  # noqa: ANN001 - websockets 的回调签名
        _handle(conn, app, allowed)

    server = serve(handler, host, port, max_size=None, ping_interval=20, ping_timeout=20)
    threading.Thread(target=server.serve_forever, name="call-ws", daemon=True).start()
    print(f"[call] ws://{host}:{port} 已就绪", flush=True)
    return server


def _handle(conn, app, allowed_origins) -> None:  # noqa: ANN001
    origin = ""
    try:
        origin = (conn.request.headers.get("Origin") or "").strip()
    except Exception:  # noqa: BLE001 - 拿不到 Origin 不致命（本机 curl/脚本没有）
        origin = ""

    def send(msg: dict) -> None:
        with send_lock:
            try:
                conn.send(json.dumps(msg, ensure_ascii=False))
            except Exception:  # noqa: BLE001 - 客户端已断开，发送失败不再是错误
                pass

    send_lock = threading.Lock()

    if allowed_origins and origin and origin not in allowed_origins:
        send({"t": "error", "code": "origin", "msg": "来源不被允许"})
        conn.close()
        return

    if not _call_lock.acquire(blocking=False):
        send({"t": "error", "code": "busy", "msg": "已有一通电话在进行"})
        conn.close()
        return

    session: call_session.CallSession | None = None
    hung_up = False
    try:
        session = _open(conn, app, send)
        if session is None:
            return
        for raw in conn:
            message = _parse(raw)
            if message is None:
                continue
            kind = message.get("t")
            if kind == "audio":
                session.feed(_b64(message.get("pcm")), sequence=message.get("seq"),
                             sent_ms=message.get("sent_ms"))
            elif kind == "barge":
                session.barge(message.get("played_ms"))
            elif kind == "mode":
                session.set_mode(message.get("mode"))
            elif kind == "ping":
                send({"t": "pong", "ts": message.get("ts")})
            elif kind == "hangup":
                hung_up = True
                break
    except Exception as exc:  # noqa: BLE001 - 连接级异常只断这一通
        print(f"[call] connection error {type(exc).__name__}: {str(exc)[:160]}", flush=True)
    finally:
        try:
            if session is not None:
                session.close()
        finally:
            _call_lock.release()
            if hung_up:
                send({"t": "ended"})
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def _open(conn, app, send) -> call_session.CallSession | None:
    """等客户端的 `start`，然后开一通电话。"""
    try:
        first = conn.recv()
    except Exception:  # noqa: BLE001
        return None
    message = _parse(first)
    if not message or message.get("t") != "start":
        send({"t": "error", "code": "protocol", "msg": "第一条消息必须是 start"})
        conn.close()
        return None

    mode = message.get("mode") or "general"
    conversation_id = message.get("conversation_id") or ""
    policy = message.get("endpoint_policy", "segmenter")
    if policy not in call_session.POLICIES:
        send({"t": "error", "code": "start", "msg": "未知通话端点策略"})
        conn.close()
        return None
    capture_requested = message.get("capture_feedback") is True
    if capture_requested and not _local_capture_peer(conn):
        send({"t": "error", "code": "start", "msg": "组内采集只支持本机连接"})
        conn.close()
        return None
    try:
        capture = _capture_build() if capture_requested else None
        session = call_session.CallSession(app, send, mode=mode, conversation_id=conversation_id,
                                           endpoint_policy=policy, capture_build=capture)
        session.start()
    except Exception as exc:  # noqa: BLE001 - 模型加载失败要能看见原因
        print(f"[call] start failed {type(exc).__name__}: {str(exc)[:200]}", flush=True)
        send({"t": "error", "code": "start", "msg": f"启动失败：{type(exc).__name__}"})
        conn.close()
        return None
    return session


def _parse(raw) -> dict | None:
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        data = json.loads(raw)
    except Exception:  # noqa: BLE001 - 坏帧直接丢，不断连接
        return None
    return data if isinstance(data, dict) else None


def _b64(value) -> bytes:
    import base64

    if not value:
        return b""
    try:
        return base64.b64decode(value, validate=False)
    except Exception:  # noqa: BLE001 - 解码失败当空帧（VAD 会自然忽略）
        return b""
