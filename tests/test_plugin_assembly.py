"""Check dispatch and boundaries independently of retrieval quality."""
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import Mock

from memory_lab.contracts import Ranking, Request, Session, Turn
from memory_lab.engine import LabEngine
from memory_lab.matrix import AXES, PLANS, PLUGIN_DEFAULTS
from memory_lab.plugins import assemble, compose_plan, default_registry

NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)
ITEM = Session("a", NOW, (Turn("user", "apple pie"),))
QUERY = Request("apple", NOW)


class AssemblyTests(TestCase):
    def test_every_slot_can_be_replaced_without_changing_other_selections(self):
        self.assertEqual(set(AXES), set(PLUGIN_DEFAULTS))
        for axis, name in PLUGIN_DEFAULTS.items():
            with self.subTest(axis=axis):
                registry = default_registry()
                config, specs = registry.select({})
                spec = specs[axis]
                spy = Mock(wraps=spec.function)
                registry.register(axis, "probe", spy, providers=spec.providers,
                                  requires=spec.requires, implements=name)
                with assemble({axis: "probe"}, registry=registry) as engine:
                    engine.ingest(ITEM)
                    result = engine.retrieve(QUERY)
                spy.assert_called_once()
                self.assertEqual(result.trace["selected"], config | {axis: "probe"})
                steps = Counter(result.trace["executed"]) + Counter(result.trace["writes"])
                self.assertEqual(steps, Counter({a: 1 for a in AXES}))
                self.assertEqual(result.context, (("a", "apple pie"),))

    def test_custom_reranker_without_modifying_retriever(self):
        registry = default_registry()
        def reverse(ranking, rows, query):
            return replace(ranking, ids=ranking.ids[::-1])
        registry.register("D4", "reverse", reverse)
        with assemble({"D4": "reverse"}, registry=registry) as lab:
            lab.ingest(ITEM)
            lab.ingest(replace(ITEM, id="b"))
            r = lab.retrieve(QUERY)
            self.assertEqual(r.trace["recalled"], ("b", "a"))
            self.assertEqual(r.ranking.ids, ("a", "b"))
            self.assertEqual([sid for sid, _ in r.context], ["a", "b"])
        with self.assertRaises(ValueError):
            assemble({"D4": "reverse"})

    def test_validation_is_early(self):
        registry = default_registry()
        with self.assertRaises(ValueError):
            registry.register("A4", "pool", lambda rows: rows)
        with self.assertRaises(ValueError):
            registry.register("D4", "wrong", lambda x: x)
        create = Mock()
        registry.register("B1", "probe", create)
        for options in ({"D9": "new"}, {"A4": "entity"}, {"B2": "chunk"}, {"D2": "aliases"},
                        {"D4": "cross"}, {"D5": "adaptive"}, {"D3": "dense"},
                        {"B2": "summary_tree"}, {"D5": ["window", "fair"]}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                assemble({"B1": "probe", **options}, registry=registry)
        create.assert_not_called()

    def test_no_unregistered_strategy_can_leak_into_frozen_engine(self):
        p = PLANS["EXP-0004"]
        with self.assertRaisesRegex(ValueError, "frozen"):
            LabEngine(replace(p, strategies=p.strategies | {"D4": "cross"}))
        with self.assertRaisesRegex(ValueError, "unregistered"):
            LabEngine(replace(p, id="new", strategies=PLUGIN_DEFAULTS | {"D4": "cross"}))
        self.assertEqual(compose_plan({"D4": "recent"}), compose_plan({"D4": "recent", "A2": "all"}))
        self.assertNotEqual(compose_plan({}).id, compose_plan({"D4": "recent"}).id)

    def test_guardrails_bound_even_custom_plugins(self):
        for axis, plugin in (
            ("C3", lambda rows, req: rows + (replace(ITEM, id="x"),)),
            ("A3", lambda rows: (replace(rows[0], scope="other"),)),
            ("D3", lambda index, query, k: Ranking(("x",))),
            ("D4", lambda rank, rows, query: Ranking(("x",))),
            ("D5", lambda rows, rank, req: (("a", "apple pie"),)),
            ("D5", lambda rows, rank, req: (("a", "fake"),)),
        ):
            with self.subTest(axis=axis):
                reg = default_registry()
                reg.register(axis, "bad", plugin)
                with assemble({axis: "bad"}, registry=reg) as lab:
                    lab.ingest(ITEM)
                    with self.assertRaisesRegex(ValueError, axis):
                        lab.retrieve(replace(QUERY, budget=5))

    def test_filters_before_external_call_and_off_short_circuit(self):
        for trigger in ("always", "off"):
            summary = Mock(return_value="apple")
            with assemble({"B2": "summary_tree", "D1": trigger}, summarize=summary) as lab:
                lab.ingest(ITEM)
                for i, options in enumerate((dict(scope="other"), dict(allowed=False),
                                             dict(at=NOW + timedelta(seconds=1)), dict(expires=NOW))):
                    lab.ingest(replace(ITEM, id=str(i), **options))
                result = lab.retrieve(QUERY)
                if trigger == "always":
                    summary.assert_called_once_with(ITEM)
                else:
                    summary.assert_not_called()
                    self.assertEqual(result.trace["executed"], ["E1", "D1"])

    def test_cli_rejects_duplicate_choices_and_exports_actual_configuration(self):
        import io
        import json
        import tempfile
        from contextlib import redirect_stderr, redirect_stdout
        from pathlib import Path
        from unittest.mock import patch
        from memory_lab.__main__ import main

        with patch("sys.argv", ["lab", "--compose", "D4=score", "D4=recent"]), \
                redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as err:
            main()
        self.assertEqual(err.exception.code, 2)
        with tempfile.TemporaryDirectory() as directory:
            args = ["lab", "--compose", "A3=extract", "D4=recent", "D5=window",
                    "--output", directory, "--limit", "1"]
            with patch("sys.argv", args), patch("memory_lab.runner.git", return_value=""), \
                    redirect_stdout(io.StringIO()):
                main()
            run, = Path(directory).iterdir()
            manifest = json.loads((run / "manifest.json").read_bytes())
            plan, = manifest["config"]["plans"]
            row = json.loads((run / "cases.jsonl").read_bytes())
            self.assertEqual(row["experiment"], plan["id"])
            self.assertEqual(row["trace"]["selected"], plan["strategies"])
            self.assertEqual(row["trace"]["selected"]["D4"], "recent")
            self.assertEqual(row["trace"]["executed"][-3:], ["D3", "D4", "D5"])
