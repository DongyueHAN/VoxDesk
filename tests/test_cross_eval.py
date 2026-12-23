from subprocess import CompletedProcess
from unittest.mock import patch

from memory_lab.cross_eval import HISTORY, PROBES, QwenCompletion, evaluate
from memory_lab.vector_index import VectorIndex


def test_crossed_layers_and_answer_are_independent():
    messages, pairs, batches = [], [], []

    def embed(texts):
        batches.append(texts)
        return [[1., 0.] for _ in texts]

    def rerank(query, texts):
        pairs.append(texts)
        return list(range(len(texts)))

    def model(prompt, tools):
        assert not tools
        messages.append(prompt[-1]["content"])
        return (dict(message=dict(content="未知。"), finish_reason="stop"),
                dict(prompt_tokens=20, completion_tokens=1))

    with VectorIndex(":memory:", embed, model="test", revision="1", dimension=2) as index:
        report = evaluate(index, rerank, model)
    assert report["encoded"] == len(batches[0]) == sum(len(s.turns) for s in HISTORY)
    assert all(len(batch) == 1 for batch in batches[1:])
    assert len(messages) == 16 * len(PROBES)
    assert len(pairs) == len(messages) // 2
    assert all("铜牌" not in text and "雪楼" not in text for text in messages)
    arms = report["arms"]
    assert len({tuple(a["config"].items()) for a in arms}) == 16
    for arm in arms:
        assert arm["means"]["exact"] == .25
        assert arm["means"]["prompt_tokens"] == 20
        correction, alias, _, unknown = arm["rows"]
        assert unknown["evidence"] is None
        assert correction["exact"] == 0
        assert len(alias["query"]["subqueries"]) == (2 if arm["config"]["D2"] == "multi" else 1)
        for row in arm["rows"]:
            if row["evidence"]:
                assert row["citations"]
    assert any(r["evidence"] and not r["exact"] for a in arms for r in a["rows"])


def test_qwen_generation_counters_and_truncation():
    client = QwenCompletion("llama-completion", "model.gguf")
    log = b"prompt eval time = 23 ms / 50 tokens\ntotal time = 30 ms / 52 tokens"
    for suffix, reason in ((" [end of text]", "stop"), ("", "length")):
        run = CompletedProcess([], 0, ("西桥" + suffix).encode(), log)
        with patch("memory_lab.cross_eval.subprocess.run", return_value=run):
            choice, usage = client([dict(role="user", content="在哪里？")], False)
        assert choice == dict(message=dict(content="西桥"), finish_reason=reason)
        assert usage == dict(prompt_tokens=50, completion_tokens=2 + int(reason == "stop"))
