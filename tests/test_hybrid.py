from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import Mock, patch

from memory_lab.contracts import Case, Request, Session, Turn
from memory_lab.hybrid import ROUTES, _search, compare
from memory_lab.plugin_search import Query
from memory_lab.plugins import assemble, default_registry
from memory_lab.vector_index import VectorIndex

NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)
ROWS = tuple(Session(key, NOW, (Turn("user", text),)) for key, text in (
    ("a", "car"), ("b", "new car"), ("c", "automobile")))
QUERY = Request("car", NOW, candidate_k=3, rerank_k=2, context_k=1, context_budget=3)
MODEL = dict(model="synthetic", revision="1", dimension=2)


def embed(texts):
    return [[1, 0] if text == "car" else [0, 1] for text in texts]


class HybridTests(TestCase):
    def test_fuse_before_cutoff_with_native_scores_and_absent_hits(self):
        index = Mock(rows=ROWS)
        index.lexical_scores.return_value = {"a": -4.0, "b": -2.0}
        index.dense_scores.return_value = {"c": 1.0, "b": .6, "a": -1.0}
        rrf = _search(index, Query("car"), 1, mode="rrf")
        self.assertEqual(rrf.ids, ("a",))
        self.assertEqual(rrf.details["route_counts"], {"rrf": 3, "dense": 3, "lexical": 2})
        self.assertEqual(rrf.details["overlap_count"], 2)
        self.assertEqual(rrf.details["dedup_key"], "indexed_row_id")
        routes = rrf.details["routes"]["a"]
        self.assertEqual(routes["dense"], dict(rank=3, score=-1.0))
        self.assertEqual(routes["lexical"], dict(rank=1, score=-4.0))
        self.assertAlmostEqual(routes["rrf"]["score"], 1/61 + 1/63)

        weighted = _search(index, Query("car"), 3, mode="weighted")
        self.assertEqual(weighted.ids, ("b", "a", "c"))
        self.assertAlmostEqual(weighted.details["routes"]["b"]["weighted"]["score"], .65)
        self.assertNotIn("lexical", weighted.details["routes"]["c"])

    def test_single_routes_are_lazy_and_reject_leaks_even_below_k(self):
        index = Mock(rows=ROWS)
        index.lexical_scores.return_value = {}
        index.dense_scores.return_value = {"a": 1.0}
        self.assertFalse(_search(index, Query("new"), 1, mode="lexical").ids)
        index.dense_scores.assert_not_called()
        self.assertEqual(_search(index, Query("new"), 1, mode="exact").ids, ("a",))
        index.lexical_scores.assert_called_once()
        index.dense_scores.return_value["secret"] = 0.0
        with self.assertRaisesRegex(ValueError, "unauthorized"):
            _search(index, Query("new"), 1, mode="weighted")

    def test_same_d4_receives_one_distinct_list_per_strategy(self):
        registry = default_registry()
        reverse = Mock(side_effect=lambda ranking, rows, query:
                       replace(ranking, ids=ranking.ids[::-1]))
        registry.register("D4", "reverse", reverse)
        with VectorIndex(":memory:", embed, **MODEL) as index:
            index.sync(ROWS)
            for mode in ROUTES:
                with self.subTest(mode=mode):
                    with self.assertRaisesRegex(ValueError, "requires"):
                        assemble(dict(D3=mode), registry=registry)
                    with assemble(dict(B3="persistent", D3=mode, D4="reverse"),
                                  registry=registry, vector_index=index) as engine:
                        for row in ROWS:
                            engine.ingest(row)
                        result = engine.retrieve(QUERY)
                    ids = result.trace["recalled"]
                    self.assertEqual(len(ids), len(set(ids)))
                    self.assertEqual(result.ranking.ids, ids[::-1][:2])
                    self.assertEqual(result.context[0][0], ids[-1])
                    self.assertEqual(result.trace["executed"].count("D3"), 1)
                    self.assertEqual(result.trace["executed"].count("D4"), 1)
        self.assertEqual(reverse.call_count, len(ROUTES))

    def test_identical_sibling_chunks_survive_route_deduplication(self):
        row = replace(ROWS[0], turns=ROWS[0].turns * 2)
        with VectorIndex(":memory:", embed, **MODEL) as index:
            for mode in ("rrf", "weighted"):
                with assemble(dict(B2="turn", B3="persistent", D3=mode),
                              vector_index=index) as engine:
                    engine.ingest(row)
                    index.sync(engine.index_rows())
                    result = engine.retrieve(QUERY)
                self.assertEqual(len({c.id for c in result.recalled}), 2)
                self.assertEqual(result.ranking.details["overlap_count"], 2)
                for c in result.recalled:
                    self.assertEqual({r.route for r in c.routes}, {mode, "lexical", "dense"})
                    self.assertEqual(c.chunk.source.id, row.id)

    def test_compare_fixed_visibility_budget_and_acceleration(self):
        hidden = (replace(ROWS[0], id="private", persona="other"),
                  replace(ROWS[0], id="future", at=NOW + timedelta(days=1)),
                  replace(ROWS[0], id="expired", expires=NOW),
                  replace(ROWS[0], id="project", scope="work"))
        case = Case("q", "toy", ROWS + hidden, QUERY, frozenset({"a"}),
                    forbidden=frozenset(s.id for s in hidden))
        with (VectorIndex(":memory:", embed, **MODEL) as slow,
              VectorIndex(":memory:", embed, **MODEL, accelerated=True) as fast):
            for index in (slow, fast):
                index.sync(ROWS)  # missing private rows would fail any unfiltered lookup
            with self.assertRaises(ValueError):
                compare(case, slow, slow)
            report = compare(case, slow, fast)
            for mode in ROUTES:
                pair = report["strategies"][mode]
                stats = pair["reference"]
                self.assertEqual(stats["eligible"], 3)
                self.assertEqual(stats["recall_at_candidate_k"], 1)
                self.assertFalse(stats["forbidden_candidate"])
                self.assertLessEqual(stats["counts"]["chars"], 3)
                if mode != "lexical":
                    self.assertTrue(all(pair["parity"].values()))
            with patch.object(fast, "dense_scores", return_value={"a": .9, "c": 0., "b": 0.}):
                self.assertFalse(compare(case, slow, fast)["strategies"]["exact"]["parity"]["routes"])
