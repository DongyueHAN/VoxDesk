"""Private subprocess for a fresh MEM-07 host profile."""
import json
import os
from pathlib import Path
import sys

from events import EventStore
from g1 import Host, Memory

# 与 dsh_bridge.turn 的 G1 opt-in 宿主身份逐字一致（隔离合成身份）。
G1_HOST = ("isolated-user", "dsh-lab", "companion")


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    if root != Path.cwd() / ".scratch/dsh/data" or (root / "events.db").exists():
        raise ValueError("expected empty isolated DSH state")
    with EventStore(root / "events.db") as db:
        texts = json.loads(sys.argv[2])
        if os.environ.get("VOXDESK_RECALL_GATEWAY") == "g1":
            memory = Memory(db, Host(*G1_HOST))
            last = None
            for i, text in enumerate(texts):
                last = memory.record_message("seed", "user", text, request_id=str(i))
            if last is not None:
                memory.close_session("seed", last)
        else:
            for i, text in enumerate(texts):
                db.append_message("seed" + str(i), dict(role="user", text=text, content=text))
