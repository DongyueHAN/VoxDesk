"""Check evidence against the currently visible store, including after reopening it."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from contextlib import closing
from tempfile import TemporaryDirectory
from unittest import TestCase

from memory_lab.contracts import Request
from memory_lab.plugins import assemble
from memory_lab.provenance import Record, Source, make_session


NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)
DAY = timedelta(days=1)
REQ = Request("build", NOW, scope="lab")


def document(version, text, when=NOW, scope="lab"):
    return make_session(Source("guide", "document", version),
                        [Record("p1", "paragraph", text, locator="page 3")],
                        when, scope=scope, key="guide")


class PipelineEvidenceTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "records.sqlite"

    def open_lab(self):
        return assemble({"A1": "documents", "B1": "sqlite", "C2": "latest"}, path=self.path)

    def test_tool_chain_survives_reopen_but_not_revocation_or_expiry(self):
        records = [Record("m", "message", "check build"),
                   Record("c", "tool_call", "run tests", "m"),
                   Record("r", "tool_result", "build failed", "c", "exit=1")]
        row = make_session(Source("run", "coding_session", "1"), records,
                           NOW, scope="lab", expires=NOW + DAY)
        with self.open_lab() as lab:
            lab.ingest(row)
            result = lab.retrieve(REQ)
            self.assertEqual([e.parent_id for e in result.evidence], [None, "m", "c"])
            self.assertEqual({e.chunk_id for e in result.evidence}, {result.recalled[0].id})
        with self.open_lab() as lab:
            self.assertEqual([lab.resolve(e, REQ) for e in result.evidence],
                             [r.text for r in records])
            for denied in (replace(REQ, scope="elsewhere"), replace(REQ, now=NOW + DAY)):
                with self.assertRaises(ValueError):
                    lab.resolve(result.evidence[-1], denied)
            # Simulate the trusted access controller revoking the persisted record.
            with closing(sqlite3.connect(self.path)) as auth, auth:
                auth.execute("UPDATE lab_sessions SET body=json_set(body, '$.allowed', json('false')) "
                             "WHERE sid=?", (row.id,))
            self.assertFalse(lab.store.all()[0].allowed)
            self.assertFalse(lab.retrieve(REQ).evidence)
            with self.assertRaises(ValueError):
                lab.resolve(result.evidence[-1], REQ)

    def test_document_version_and_historical_cutoff(self):
        old = document("v1", "build planned", NOW - DAY)
        new = document("v2", "build tested")
        past = replace(REQ, as_of=NOW - DAY)
        with self.open_lab() as lab:
            lab.ingest(old)
            first, = lab.retrieve(REQ).evidence
            lab.ingest(new)
        with self.open_lab() as lab:
            last, = lab.retrieve(REQ).evidence
            self.assertEqual((first.source.version, last.source.version), ("v1", "v2"))
            self.assertNotEqual(first.chunk_id, last.chunk_id)
            self.assertEqual(lab.resolve(first, past), "build planned")
            self.assertEqual(lab.resolve(last, REQ), "build tested")
            self.assertEqual(lab.retrieve(past).evidence, (first,))
            for ev, req in ((first, REQ), (last, past)):
                with self.assertRaises(ValueError):
                    lab.resolve(ev, req)
            lab.forget(old.id)
        with self.open_lab() as lab:
            with self.assertRaises(ValueError):
                lab.resolve(first, past)
            self.assertEqual(lab.resolve(last, REQ), "build tested")

    def test_reused_source_id_cannot_rebind_old_evidence(self):
        original = document("1", "build passed")
        with self.open_lab() as lab:
            lab.ingest(original)
            previous, = lab.retrieve(REQ).evidence
            for replacement in (document("1", "build failed"),
                                document("1", "build passed", scope="other")):
                lab.forget(original.id)
                lab.ingest(replacement)
                req = replace(REQ, scope=replacement.scope)
                current, = lab.retrieve(req).evidence
                self.assertEqual(lab.resolve(current, req), replacement.text)
                with self.assertRaises(ValueError):
                    lab.resolve(previous, req)
