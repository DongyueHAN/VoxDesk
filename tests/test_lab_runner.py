from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from memory_lab.matrix import PLANS
from memory_lab.archive import archive
from memory_lab.runner import run, digest


class RunTests(unittest.TestCase):
    def setUp(self):
        # Unit tests do not require a checkout or inherited Git environment.
        git = patch("memory_lab.runner.git", side_effect=lambda cmd,*_: "0"*40 if cmd=="rev-parse" else "")
        git.start()
        self.addCleanup(git.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def bench(self, ids, **kwargs):
        with redirect_stdout(io.StringIO()):
            return run(
                dataset="zh", experiments=ids, data=self.root, output=self.root, limit=2, **kwargs
            )

    def test_no_overwrites_and_hashes(self):
        a, report = self.bench(["EXP-0005"])
        b, _ = self.bench(["EXP-0005"])
        self.assertNotEqual(a, b)
        self.assertEqual(report["EXP-0005"]["all"]["n"], 2)
        for name, sha in json.loads((a / "checksums.json").read_text()).items():
            self.assertEqual(digest(a / name), sha)

    def test_archives_require_valid_checksums_and_do_not_overwrite(self):
        a, _ = self.bench(["EXP-0005"])
        path = self.root / "archive"
        receipt = archive(a,path)
        self.assertEqual(receipt["run"], a.name)
        with self.assertRaises(FileExistsError):
            archive(a,path)
        (a / "cases.jsonl").write_text("")
        with self.assertRaises(ValueError):
            archive(a,path)

    def test_replay_and_failure_evidence(self):
        replay = self.root / "source.jsonl"
        row = dict(experiment="EXP-0018", case_id="zh-001", query=None)
        replay.write_text(json.dumps(row), encoding="utf-8")
        with self.assertRaises(KeyError):
            self.bench(["EXP-0018"], replay_path=replay)
        self.assertEqual(len(list(self.root.glob("*/failed.txt"))), 1)
        with replay.open("a", encoding="utf-8") as stream:
            stream.write("\n" + json.dumps(dict(row, case_id="zh-002", query="我的专业")))
        _, report = self.bench(["EXP-0018"], replay_path=replay)
        self.assertEqual(report["EXP-0018"]["all"]["triggered"], 0.5)

    def test_explicit_doubles(self):
        with self.assertRaises(ValueError):
            self.bench(["EXP-0027"])
        path, report = self.bench(list(PLANS), scripted=True)
        self.assertEqual(set(report), set(PLANS))
        info = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(info["config"]["host"], "scripted")

    def test_parallel_order(self):
        path, _ = self.bench(["EXP-0005", "EXP-0006"], jobs=2)
        rows = [
            json.loads(x) for x in (path / "cases.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual([r["id"] for r in rows], ["zh-001", "zh-001", "zh-002", "zh-002"])
