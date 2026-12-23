"""隔离 DSH G1 接线：播种走授权时间线，桥接 opt-in 绑定入口。"""
import json
import os
from pathlib import Path
import subprocess
import sys

from events import EventStore
from g1 import Host, Memory
from recall_gateway import RecallGateway

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "memory_lab" / "dsh" / "seed.py"
HOST = Host("isolated-user", "dsh-lab", "companion")


def test_seed_g1_mode_seeds_authorized_timeline(tmp_path):
    data = tmp_path / ".scratch" / "dsh" / "data"
    data.mkdir(parents=True)
    env = dict(os.environ, PYTHONPATH=str(ROOT), VOXDESK_RECALL_GATEWAY="g1",
               VOXDESK_DSH_TEST="1", PYTHONUTF8="1")
    subprocess.run([sys.executable, str(SEED), str(data),
                    json.dumps(["青瓷书签刻的是落霞。", "晴川画册放在石榴柜。"])],
                   cwd=tmp_path, env=env, check=True, capture_output=True)
    with EventStore(data / "events.db") as store:
        gateway = RecallGateway(Memory(store, HOST), mode="tool")
        result = gateway.query("青瓷书签", request_id="r1")
        assert [hit["text"] for hit in result["hits"]] == ["青瓷书签刻的是落霞。"]
        other = gateway.query("晴川画册", request_id="r2")
        assert [hit["text"] for hit in other["hits"]] == ["晴川画册放在石榴柜。"]
