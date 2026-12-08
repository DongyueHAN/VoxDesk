"""演示用 LLM：不联网、不读 API key，按关键词回固定短句。

**只在 `VOXDESK_LLM=echo` 时由组合根注入**（`server._make_llm()`），用来：
- 本机没有 DeepSeek key 也能走完"说完 → 出声"的整条通话链路；
- 演示断网时彩排（真断网时 DeepSeek 会 502，观感很差）。

回复刻意写成**短句多句号**：通话页按句合成 TTS，句号越密，首音越早——
这正好也是演示时能"听出来"的差别。
"""

from __future__ import annotations

import time
from typing import Iterator

from providers import Reply

FALLBACK = "我听到了。这是演示模式，没有接大模型。真的模型接上以后，这里会是一句完整的回答。"


class EchoLLM:
    """`LLMProvider` 的离线实现（complete + complete_stream 两条都要有）。"""

    model = "echo-demo"

    def __init__(self, token_ms: int = 45) -> None:
        self.token_ms = max(0, int(token_ms))

    # ------------------------------------------------------------------ 协议

    def complete(
        self,
        messages: list[dict],
        *,
        tools=None,
        max_rounds: int = 3,
        max_tokens: int = 900,
        temperature: float = 0.7,
    ) -> Reply:  # noqa: ARG002 - 离线实现忽略这些参数
        start = time.perf_counter()
        text = self.answer(messages)
        return Reply(text=text, llm_ms=(time.perf_counter() - start) * 1000, model=self.model)

    def complete_stream(
        self,
        messages: list[dict],
        *,
        max_tokens: int = 900,
        temperature: float = 0.7,
    ) -> Iterator[str]:  # noqa: ARG002
        for piece in _chunks(self.answer(messages)):
            if self.token_ms:
                time.sleep(self.token_ms / 1000.0)
            yield piece

    # ------------------------------------------------------------------ 文本

    def answer(self, messages: list[dict]) -> str:
        last = ""
        for msg in reversed(messages or []):
            if msg.get("role") == "user":
                last = str(msg.get("content") or "").strip()
                break
        if not last:
            return FALLBACK
        if any(word in last for word in ("你好", "您好", "在吗", "嗨")):
            return "我在。你说，我听着。"
        if any(word in last for word in ("打断", "插话")):
            return "你随时可以打断我。你一开口，我就停下来听你说。"
        if any(word in last for word in ("电话", "通话", "麦克风")):
            return "现在是通话模式。你说完一句，我就接上，不用按键。说完停下来，我这边就会开始回答。"
        if any(word in last for word in ("记住", "记一下", "别忘了")):
            return "我听到了。不过演示模式还没有接记忆，真的接上之后，这句话会被单独存成一条。"
        brief = last if len(last) <= 24 else last[:24] + "…"
        return f"我听到的是：{brief}。这是演示模式，回复是固定的。换成真模型，这里就会接上你的问题。"


def _chunks(text: str, size: int = 7) -> list[str]:
    """按标点切小段（模拟 token 流），保证前端能看到逐段增长的效果。"""
    out: list[str] = []
    buf = ""
    for ch in text:
        buf += ch
        if len(buf) >= size or ch in "。！？，、；：\n":
            out.append(buf)
            buf = ""
    if buf:
        out.append(buf)
    return out
