"""Persistent B3 checks with deterministic, instrumented encoder calls."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from memory_lab.contracts import Session, Turn
from memory_lab.provenance import Source
from memory_lab.vector_index import VectorIndex


def row(key, text):
    return Session(key, datetime(2026, 1, 1, tzinfo=timezone.utc), (Turn("user", text),))


A = row("a", "east")
B = row("b", "north")
C = row("c", "west")
AXES = {"east": [2., 0.], "north": [0., 1.], "west": [-1., 0.], "ask": [1., 1.]}


class VectorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "vectors.sqlite"
        self.embed = Mock(side_effect=lambda texts: [AXES[t] for t in texts])

    def index(self, **kwargs):
        options = dict(model="fixture", revision="v1", dimension=2)
        options.update(kwargs)
        return VectorIndex(self.path, self.embed, **options)

    def test_reopen_and_search_authorized_subset_only(self):
        with self.index() as index:
            self.assertEqual(index.sync([A, B, C]), 3)
            self.embed.assert_called_once_with(["east", "north", "west"])
        self.embed.reset_mock()
        with self.index() as index:
            self.assertEqual(index.sync([A, B, C]), 0)
            self.assertEqual(index.dense_scores([C, B], "east"), {"b": 0., "c": -1.})
            self.assertEqual(index.dense_scores([], "north"), {})
            with self.assertRaisesRegex(ValueError, "unauthorized"):
                index.dense_scores([replace(A, allowed=False)], "ask")
        self.embed.assert_called_once_with(["east"])

    def test_upsert_prune_delete_and_version_change(self):
        revised = replace(A, origin=Source("a", "session", "v2"))
        changed = replace(revised, turns=C.turns)
        with self.index() as index:
            index.sync([A, B])
            with self.assertRaisesRegex(ValueError, "stale"):
                index.dense_scores([revised], "ask")
            self.assertEqual(index.upsert([revised, B, C]), 2)
            self.embed.assert_called_with(["east", "west"])
            with self.assertRaisesRegex(ValueError, "stale"):
                index.dense_scores([changed], "ask")
            self.assertEqual(index.upsert([changed]), 1)
            self.assertEqual(index.dense_scores([B, changed], "east"), {"b": 0., "a": -1.})
            self.assertEqual(index.sync([changed, C]), 0)
            index.delete(["c"])
            for stale in (A, B, C):
                with self.assertRaisesRegex(ValueError, "stale"):
                    index.dense_scores([stale], "ask")
            self.assertEqual(index.dense_scores([changed], "east"), {"a": -1.})

    def test_model_identity_requires_rebuild_and_invalidates_existing_reader(self):
        with self.index() as original:
            original.sync([A])
            for changed in (dict(model="other"), dict(dimension=3), dict(revision="v2")):
                with self.index(**changed) as index:
                    with self.assertRaisesRegex(ValueError, "incompatible"):
                        index.dense_scores([A], "ask")
                    with self.assertRaisesRegex(ValueError, "incompatible"):
                        index.sync([A])
            with self.index(revision="v2") as index:
                self.assertEqual(index.sync([A], rebuild=True), 1)
                self.assertEqual(index.dense_scores([A], "east"), {"a": 1.})
            with self.assertRaisesRegex(ValueError, "incompatible"):
                original.dense_scores([A], "ask")

    def test_failed_rebuild_preserves_previous_projection(self):
        with self.index() as index:
            index.sync([B])
            with self.assertRaisesRegex(ValueError, "duplicate"):
                index.sync([A, A])
            for bad in ([], [[1]], [[0, 0]], [[float("nan"), 1]]):
                with self.index(revision="v2") as writer:
                    writer.embed = lambda texts: bad
                    with self.assertRaises(ValueError):
                        writer.sync([A], rebuild=True)
                self.assertEqual(index.dense_scores([B], "north"), {"b": 1.})

    def test_accelerated_and_reference_keep_ties_and_negative_scores(self):
        rows = [C, B, A]
        with self.index() as index:
            index.sync(rows)
            reference = index.dense_scores(rows, "ask")
        with self.index(accelerated=True) as faster:
            scores = faster.dense_scores(rows, "ask")
        self.assertEqual(list(reference), ["b", "a", "c"])
        self.assertEqual(list(scores), list(reference))
        for key in scores:
            self.assertAlmostEqual(scores[key], reference[key], places=14)
