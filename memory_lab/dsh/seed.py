"""Private subprocess for a fresh MEM-07 host profile."""
import json
import os
from pathlib import Path
import sys

from events import EventStore

# 与 dsh_bridge.turn 的 G1 opt-in 宿主身份逐字一致（隔离合成身份）。
G1_HOST = ("isolated-user", "dsh-lab", "companion")


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    if root != Path.cwd() / ".scratch/dsh/data" or (root / "events.db").exists():
        raise ValueError("expected empty isolated DSH state")
    with EventStore(root / "events.db") as db:
        texts = json.loads(sys.argv[2])
        if os.environ.get("VOXDESK_RECALL_GATEWAY") == "g1":
            from g1 import Host, Memory  # 懒导入：非 G1 臂的整合副本没有 g1 模块

            memory = Memory(db, Host(*G1_HOST))
            for i, text in enumerate(texts):
                # 与旧路径播种对齐：每条历史独立会话，各自边界抽取。
                last = memory.record_message("seed" + str(i), "user", text, request_id=str(i))
                memory.close_session("seed" + str(i), last)
        else:
            for i, text in enumerate(texts):
                db.append_message("seed" + str(i), dict(role="user", text=text, content=text))
