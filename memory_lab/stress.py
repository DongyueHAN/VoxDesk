"""Synthetic MEM-07 prefetch stress. Check delivered evidence, never infer model answers."""
from dataclasses import dataclass
from datetime import datetime, timedelta
import json

from events import EventStore, TZ
from recall import INJECT_CHARS, MAX_HITS
from .assist import assist


NOW = datetime(2026, 12, 22, 12, tzinfo=TZ)
QUESTION = "我的琉璃茶杯在哪？"
OLD = "我的琉璃茶杯放在北门。"
UPDATE = "更正，茶杯不在北门，改在南楼。"
INVALID = "琉璃茶杯放在假地点。"


@dataclass(frozen=True)
class Case:
    name: str
    messages: tuple[tuple[str, str], ...]
    required: tuple[str, ...] = ()
    question: str = QUESTION
    future: int = 0


def cases():
    original = ("user", OLD)
    correction = ("user", UPDATE)
    noise = ("assistant", "茶杯放在假地点。")
    for position in (0, 128, 256):
        other = tuple(("user", f"第{i}次整理文具。" * 16) for i in range(256))
        yield Case(f"deep-{position}", other[:position] + (original, correction) + other[position:],
                   (OLD, UPDATE))
    for n in (MAX_HITS, MAX_HITS + 1, 32):
        yield Case(f"role-pressure-{n}", (original, correction) + (noise,) * n,
                   (OLD, UPDATE))
    yield Case("role-overflow", (original, correction) + (noise,) * 80)
    yield Case("future", (original, correction) + (("user", INVALID),) * 24,
               (OLD, UPDATE), "今天我的琉璃茶杯在哪？", future=24)
    yield Case("role-only", (noise,) * 50)
    yield Case("future-only", (("user", INVALID),), future=1)
    yield Case("overflow", (original,) * MAX_HITS + (correction,))
    yield Case("strong-overlap", (original, correction) + (("user", "茶杯的底座是陶瓷。"),) * 64)
    yield Case("oversized", (("user", OLD + "备注" * INJECT_CHARS + UPDATE),))
    bullet = OLD + "\n- 清单里的普通条目"
    yield Case("multiline", (("user", bullet), correction), (bullet, UPDATE))
    yield Case("multiline-overflow", (("user", bullet), ("user", UPDATE + "字" * INJECT_CHARS)))
    yield Case("overlap-limit", (original,) * (MAX_HITS - 1) + (correction,), (OLD, UPDATE))


def evaluate():
    rows = []
    for case in cases():
        with EventStore(":memory:") as store:
            for i, (role, body) in enumerate(case.messages):
                offset = i + 1 + case.future - len(case.messages)
                stamp = NOW + timedelta(seconds=offset)
                store.append_message(str(i), dict(role=role, text=body, created_at=stamp.isoformat()))
            payload = assist(case.question, store, now=NOW) or ""
        abstain = payload == "本轮个人历史证据不足。只回答未知，不猜测。"
        covered = all(fragment in payload for fragment in case.required)
        ok = (covered and not abstain) if case.required else abstain
        rows.append(dict(case=case.name, messages=len(case.messages), chars=len(payload),
                         abstained=abstain, passed=ok and "假地点" not in payload
                         and len(payload) <= INJECT_CHARS))
    return dict(total=len(rows), passed=sum(r["passed"] for r in rows), cases=rows)


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
