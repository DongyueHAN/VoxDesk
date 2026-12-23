"""Private subprocess for a fresh MEM-07 host profile."""
import json
from pathlib import Path
import sys

from events import EventStore


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    if root != Path.cwd() / ".scratch/dsh/data" or (root / "events.db").exists():
        raise ValueError("expected empty isolated DSH state")
    with EventStore(root / "events.db") as db:
        for i, text in enumerate(json.loads(sys.argv[2])):
            db.append_message("seed" + str(i), dict(role="user", text=text, content=text))
