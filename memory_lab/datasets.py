"""Pinned public corpora. Only the evaluator receives IDs, evidence and labels.

Both datasets supply local wall times without a zone. Attach VoxDesk's UTC+08
without shifting the supplied dates or times.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import warnings
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Iterable
from urllib.request import urlopen

from .contracts import Case, Request, Session, Turn

_LOCAL = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class Source:
    url: str
    sha256: str

    @property
    def filename(self) -> str:
        return self.url.rsplit("/", 1)[1]


SOURCES = {
    "longmemeval": Source(
        "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/"
        "98d7416c24c778c2fee6e6f3006e7a073259d48f/longmemeval_s_cleaned.json",
        "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442",
    ),
    "locomo": Source(
        "https://raw.githubusercontent.com/snap-research/locomo/"
        "cbfbc1dba6bc53d00625212a0f22d55ffee7c1fc/data/locomo10.json",
        "79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4",
    ),
}


def verify(name: str, path: Path) -> None:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != SOURCES[name].sha256:
        raise ValueError(f"{name} SHA-256 mismatch: {path} ({digest.hexdigest()})")


def download(name: str, directory: Path) -> Path:
    """Explicit opt-in only. Verify cached and newly downloaded files alike."""
    source = SOURCES[name]
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / source.filename
    if dest.exists():
        verify(name, dest)
        return dest
    with NamedTemporaryFile(dir=directory, delete=False) as tmp:
        partial = Path(tmp.name)
    try:
        with urlopen(source.url, timeout=60) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out)
        verify(name, partial)
        partial.replace(dest)
    finally:
        partial.unlink(missing_ok=True)
    return dest


def _lme_date(value: str) -> datetime:
    # Skip the English weekday, independent of the OS locale.
    stamp = re.sub(r" \([A-Za-z]{3}\)", "", value)
    return datetime.strptime(stamp, "%Y/%m/%d %H:%M").replace(tzinfo=_LOCAL)


def longmemeval(path: Path, *, verify_hash: bool = True) -> Iterable[Case]:
    """LongMemEval S, session retrieval. Keep corpus order within each date.

    Some same-day timestamps are later than the question, even for gold sessions.
    Preserve those sessions. Neither 'answer_...' IDs nor has_answer enter Turns.
    """
    if verify_hash:
        verify("longmemeval", path)
    with path.open(encoding="utf-8") as f:
        rows = json.load(f)
    for row in rows:
        qid = row["question_id"]
        evidence = set() if qid.endswith("_abs") else set(row["answer_session_ids"])
        if not evidence.issubset(row["haystack_session_ids"]):
            raise ValueError(f"missing gold session for {qid}")
        history, gold, excerpts = [], set(), []
        sessions = zip(row["haystack_session_ids"], row["haystack_dates"],
                       row["haystack_sessions"], strict=True)
        for i, (original_id, date, messages) in enumerate(sessions):
            sid = f"s{i}"
            turns = tuple(Turn(m["role"], m["content"]) for m in messages)
            history.append(Session(sid, _lme_date(date), turns))
            if original_id in evidence:
                gold.add(sid)
                excerpts.extend((sid, m["content"].strip()) for m in messages
                                if m.get("has_answer") is True and m["content"].strip())
        request = Request(row["question"], _lme_date(row["question_date"]))
        yield Case(qid, row["question_type"], tuple(history), request, frozenset(gold),
                   evidence=tuple(excerpts))


_MONTHS = "January February March April May June July August September October November December".split()


def _locomo_date(value: str) -> datetime:
    # E.g. "1:56 pm on 8 May, 2023". No locale-dependent %B or %p.
    clock, am_pm, _, day, month, year = value.split()
    hour, minute = map(int, clock.split(":"))
    hour = hour % 12 + {"am": 0, "pm": 12}[am_pm.lower()]
    return datetime(int(year), _MONTHS.index(month.rstrip(",")) + 1,
                    int(day), hour, minute, tzinfo=_LOCAL)


def _locomo_gold(qa: dict, turn_to_session: dict[str, str]) -> frozenset[str]:
    """Category 5 is adversarial. Exclude incomplete annotations as a whole."""
    if qa["category"] == 5:
        return frozenset()
    gold = set()
    for label in qa.get("evidence", ()):
        # The source includes "D8:6; D9:17", "D:11:26" and "D30:05".
        for raw in re.split(r"[;\s]+", label.strip()):
            match = re.fullmatch(r"D:?(\d+):(\d+)", raw)
            if not match:
                return frozenset()
            key = f"D{int(match[1])}:{int(match[2])}"
            if key not in turn_to_session:
                return frozenset()
            gold.add(turn_to_session[key])
    return frozenset(gold)


def locomo(path: Path, *, verify_hash: bool = True) -> Iterable[Case]:
    """LoCoMo10 text-only, scored at session granularity, not official QA F1.

    The dialogue has two humans. Map A/B to user/assistant and preserve names
    in the text. No question timestamp is supplied; use the last session time.
    """
    if verify_hash:
        verify("locomo", path)
    with path.open(encoding="utf-8") as f:
        examples = json.load(f)
    skipped = 0
    for example in examples:
        chat = example["conversation"]
        roles = {chat["speaker_a"]: "user", chat["speaker_b"]: "assistant"}
        sessions, turn_to_session = [], {}
        keys = sorted((k for k in chat if re.fullmatch(r"session_\d+", k)),
                      key=lambda k: int(k.split("_")[1]))
        for i, key in enumerate(keys):
            sid = f"s{i}"
            turns = []
            for m in chat[key]:
                speaker = m["speaker"]
                turns.append(Turn(roles[speaker], f"{speaker}: {m['text']}"))
                turn_to_session[m["dia_id"]] = sid
            sessions.append(Session(sid, _locomo_date(chat[key + "_date_time"]), tuple(turns)))
        history = tuple(sessions)
        now = max(s.at for s in history)
        for i, qa in enumerate(example["qa"]):
            gold = _locomo_gold(qa, turn_to_session)
            if not gold and qa["category"] != 5:
                skipped += 1
                continue
            yield Case(f"{example['sample_id']}-{i}", f"locomo-{qa['category']}",
                       history, Request(qa["question"], now), gold)
    if skipped:
        warnings.warn(f"LoCoMo: skipped {skipped} questions with missing or incomplete evidence",
                      stacklevel=2)
