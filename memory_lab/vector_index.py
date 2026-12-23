"""Offline B3 vector projection. Only sync/upsert encode source material.

The pipeline owns visibility. Search checks identities against the caller's
authorized snapshot, never scores the entire database and filters afterwards.
"""
from __future__ import annotations

from contextlib import AbstractContextManager
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
from typing import Iterable

import numpy as np

from .contracts import Embed, Session
from .provenance import source_of


class LocalEmbedding:
    """CPU BGE-small-zh-v1.5 ONNX, CLS pooling, no query instruction.

    Supply the directory containing tokenizer.json and the exported model.
    VectorIndex normalizes both sides. No model downloads or remote code.
    """

    def __init__(self, path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        root = Path(path)
        self.tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("[PAD]"))
        self.tokenizer.enable_truncation(max_length=512)
        model = root / "model.onnx"
        if not model.exists():
            model = root / "onnx" / "model.onnx"
        self.session = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])
        self.inputs = [i.name for i in self.session.get_inputs()]
        self.output = self.session.get_outputs()[0].name

    def __call__(self, texts: list[str]) -> list[list[float]]:
        result = []
        fields = {"input_ids": "ids", "attention_mask": "attention_mask",
                  "token_type_ids": "type_ids"}
        for i in range(0, len(texts), 16):
            batch = self.tokenizer.encode_batch(texts[i:i+16])
            inputs = {key: np.asarray([getattr(e, fields[key]) for e in batch], dtype=np.int64)
                      for key in self.inputs}
            hidden, = self.session.run([self.output], inputs)
            if hidden.ndim != 3:
                raise ValueError("expected token embeddings for CLS pooling")
            result.extend(hidden[:, 0, :].tolist())
        return result


def _version(row: Session):
    source = source_of(row)
    key = (source.id, source.kind, source.version, row.text)
    return sha256(json.dumps(key, ensure_ascii=False).encode()).digest()


def _unique(rows):
    by_id = {}
    for row in rows:
        if not row.id or row.id in by_id:
            raise ValueError("missing or duplicate vector key")
        by_id[row.id] = row
    return by_id


def _cosines(matrix, query, accelerated):
    def exact(i):
        return math.fsum(a * b for a, b in zip(matrix[i].tolist(), query, strict=True))

    if not accelerated:
        return [exact(i) for i in range(len(matrix))]
    scores = (matrix @ query).tolist()
    # Recompute near ties in reference arithmetic before stable sorting.
    order = sorted(range(len(scores)), key=scores.__getitem__)
    tolerance = 8 * len(query) * np.finfo(float).eps
    close = set()
    for a, b in zip(order, order[1:]):
        if scores[b] - scores[a] <= tolerance:
            close.update((a, b))
    for i in close:
        scores[i] = exact(i)
    return scores


class VectorIndex(AbstractContextManager):
    """One model snapshot per database. Model changes require explicit rebuild."""

    def __init__(self, path, embed: Embed, *, model: str, revision: str, dimension: int,
                 accelerated=False):
        if not model.strip() or not revision.strip() or type(dimension) is not int or dimension < 1:
            raise ValueError("expected model, revision and positive dimension")
        self.identity = (model, revision, dimension)
        self.embed = embed
        self.accelerated = accelerated
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS vector_model(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                model TEXT NOT NULL, revision TEXT NOT NULL, dimension INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS vectors(
                id TEXT PRIMARY KEY, version BLOB NOT NULL, unit BLOB NOT NULL);
        """)

    def close(self):
        self.db.close()

    def __exit__(self, *args):
        self.close()

    def _check_model(self, *, initialize=False):
        if initialize:
            self.db.execute("INSERT OR IGNORE INTO vector_model VALUES (1,?,?,?)", self.identity)
        current = self.db.execute("SELECT model,revision,dimension FROM vector_model").fetchone()
        if current != self.identity:
            raise ValueError("missing or incompatible vector model; sync with rebuild=True")

    def _encode(self, texts):
        vectors = np.asarray(self.embed(texts), dtype="<f8")
        if vectors.shape != (len(texts), self.identity[2]) or not np.isfinite(vectors).all():
            raise ValueError("expected one finite vector of configured dimension per input")
        lengths = np.linalg.norm(vectors, axis=1)
        if not np.isfinite(lengths).all() or (lengths == 0).any():
            raise ValueError("invalid vector norm")
        return vectors / lengths[:, None]

    def sync(self, rows: Iterable[Session], *, rebuild=False):
        """Replace the complete corpus, dropping obsolete IDs. Return encoded count."""
        return self._write(rows, complete=True, rebuild=rebuild)

    def upsert(self, rows: Iterable[Session]):
        """Incremental writes never prune unrelated IDs."""
        return self._write(rows, complete=False, rebuild=False)

    def _write(self, rows, *, complete, rebuild):
        corpus = _unique(rows)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if rebuild:
                self.db.execute("DELETE FROM vectors")
                self.db.execute("DELETE FROM vector_model")
            self._check_model(initialize=True)
            old = dict(self.db.execute("SELECT id,version FROM vectors")) if complete else {}
            if complete:
                self.db.executemany("DELETE FROM vectors WHERE id=?", ((k,) for k in old.keys()-corpus.keys()))
            changed = []
            for key, row in corpus.items():
                if not complete:
                    old.update(self.db.execute("SELECT id,version FROM vectors WHERE id=?", (key,)))
                version = _version(row)
                if old.get(key) != version:
                    changed.append((key, version))
            for i in range(0, len(changed), 128):
                batch = changed[i:i+128]
                units = self._encode([corpus[key].text for key, _ in batch])
                self.db.executemany("INSERT OR REPLACE INTO vectors VALUES (?,?,?)",
                                    ((key, version, unit.tobytes())
                                     for (key, version), unit in zip(batch, units, strict=True)))
            return len(changed)

    def delete(self, ids: Iterable[str]):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._check_model()
            self.db.executemany("DELETE FROM vectors WHERE id=?", ((key,) for key in ids))

    def dense_scores(self, rows: Iterable[Session], text: str) -> dict[str, float]:
        visible = _unique(rows)
        if not text.strip() or not visible:
            return {}
        units = []
        with self.db:
            self.db.execute("BEGIN")
            self._check_model()
            for key, row in visible.items():
                if not row.allowed:
                    raise ValueError("unauthorized vector lookup")
                stored = self.db.execute("SELECT version,unit FROM vectors WHERE id=?", (key,)).fetchone()
                if stored is None or stored[0] != _version(row):
                    raise ValueError("missing or stale vector; sync before searching")
                units.append(np.frombuffer(stored[1], dtype="<f8"))
        matrix = np.stack(units)
        if matrix.shape[1] != self.identity[2] or not np.allclose(
                np.linalg.norm(matrix, axis=1), 1.0, rtol=1e-12, atol=0):
            raise ValueError("invalid stored vector; rebuild required")
        query = self._encode([text])[0].tolist()
        scores = _cosines(matrix, query, self.accelerated)
        return dict(sorted(zip(visible, scores, strict=True), key=lambda pair: pair[1], reverse=True))
