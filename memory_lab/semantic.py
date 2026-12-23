"""Corpus-local LSA for an offline embedding control. No fitted state is shared."""
from __future__ import annotations

from collections import Counter
from math import log

import numpy as np

from .retrieval import _tokens


def lsa(texts: list[str]) -> list[list[float]]:
    """Embed [query, *documents], fitting vocabulary, IDF and axes on documents only.

    This small-corpus baseline learns co-occurrence only within this request.
    Its coordinates cannot be cached or compared across different histories.
    """
    if not texts:
        return []
    counts = [Counter(_tokens(text, mixed=True)) for text in texts]
    frequency = Counter(term for doc in counts[1:] for term in doc)
    if not frequency:
        return [[0.0] for _ in texts]

    n = len(texts) - 1
    columns = {term: i for i, term in enumerate(frequency)}
    idf = 1 + np.log((1 + n) / (1 + np.array(list(frequency.values()))))
    weights = np.zeros((n + 1, len(columns)))
    for row, doc in zip(weights, counts, strict=True):
        for term, count in doc.items():
            if term in columns:
                row[columns[term]] = 1 + log(count)
    weights *= idf
    norms = np.linalg.norm(weights, axis=1, keepdims=True)
    np.divide(weights, norms, out=weights, where=norms > 0)
    query, docs = weights[0], weights[1:]

    # For X = U S Vᵀ, diagonalize X Xᵀ = U S² Uᵀ, never the vocabulary-sized Xᵀ X.
    # Keep half the nonempty sessions (target 2..64), without splitting a tie.
    values, axes = np.linalg.eigh(docs @ docs.T)
    target = min(n, 64, max(2, np.count_nonzero(norms[1:]) // 2))
    tol = np.finfo(float).eps * n * values[-1]
    keep = values > max(tol, values[-target] - tol)
    singular = np.sqrt(values[keep])
    left = axes[:, keep]

    # X V = U S; the held-out query q V = q Xᵀ U S⁻¹.
    vectors = np.vstack(((docs @ query) @ left / singular, left * singular))
    # Do not turn numerical residue in an orthogonal projection into a cosine hit.
    vectors[np.linalg.norm(vectors, axis=1) <= tol] = 0
    return vectors.tolist()
