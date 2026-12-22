"""MEM-09 route receipts and projection offsets before pipeline assembly."""
from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import Mock

from memory_lab.contracts import Excerpt, Ranking, Request, Session, Turn
from memory_lab.plugin_search import Query, _index, _hybrid_search, _lexical_search, _recent
from memory_lab.plugins import default_registry

NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


def row(key, *texts):
    return Session(key, NOW, tuple(Turn("user", t) for t in texts))


class RouteTests(TestCase):
    def test_rrf_preserves_full_route_ranks_even_when_k_is_one(self):
        rows = (row("a", "apple apple"), row("b", "apple pie"), row("c", "pear"))
        embed = Mock(return_value=[[1, 0], [0, 1], [3, 4], [0, 0]])
        index = _index(rows, embed=embed)
        result = _hybrid_search(index, Query("apple"), 1)
        self.assertEqual(result.ids, ("b",))
        self.assertEqual(set(result.details["routes"]), {"b"})
        routes = result.details["routes"]["b"]
        self.assertEqual(routes["dense"], dict(rank=1, score=0.6))
        self.assertEqual(routes["rrf"], dict(rank=1, score=1/61 + 1/62))
        self.assertEqual(routes["lexical"]["rank"], 2)
        # The stronger lexical match is absent from the dense route.
        lexical = _lexical_search(index, Query("apple"), 2).details["routes"]
        self.assertLess(lexical["a"]["lexical"]["score"], routes["lexical"]["score"])
        self.assertEqual(routes["lexical"], lexical["b"]["lexical"])
        embed.assert_called_once()

    def test_missing_routes_and_unscored_recent(self):
        rows = (row("a", "apple"), row("b", "pear"))
        index = _index(rows, embed=lambda _: [[1], [1], [0]])
        routes = _hybrid_search(index, Query("apple"), 2).details["routes"]
        self.assertEqual(set(routes["a"]), {"lexical", "rrf"})
        self.assertEqual(set(routes["b"]), {"dense", "rrf"})
        self.assertEqual(_recent(index, Query(""), 1).details["routes"],
                         {"b": {"recent": {"rank": 1, "score": None}}})
        score = _lexical_search(index, Query("apple"), 1).details["routes"]["a"]["lexical"]
        self.assertAlmostEqual(score["score"], -1e-6, places=12)

    def test_window_keeps_second_identical_occurrence_and_prefix_stays_at_zero(self):
        s = row("a", "database example", "database")
        request = Request("database", NOW, budget=8)
        ranking = Ranking(("a",), {"terms": ["database"]})
        registry = default_registry()
        for mode in registry.catalog()["D5"]:
            with self.subTest(mode=mode):
                fn = registry.select({"D5": mode})[1]["D5"].function
                if mode in {"passthrough", "dedup", "expand", "compress"}:
                    # Literal evidence modes must not clip a turn to a matching prefix.
                    delivery = fn((s,), ranking, request)
                    self.assertEqual(delivery.excerpts, ())
                    self.assertEqual(delivery.report["issues"], {"a": "budget"})
                    self.assertEqual(delivery.report["status"], "insufficient")
                    continue
                start = len("database example ") if mode.startswith("window") else 0
                self.assertEqual(fn((s,), ranking, request),
                                 (Excerpt("a", "database", start, start + 8),))
