"""Optional hybrid ranking: full-text hits merged with semantic hits from local Ollama vectors.

Turned on with `SPORFAVN_EMBEDDINGS=ollama`. Only requires Ollama running locally with
the model (default `nomic-embed-text`); no extra Python packages. If Ollama does not
respond, search silently falls back to full text.

The ranker works on note IDs and text only, so it knows nothing about scopes or the
index beyond the `vectors` table it caches embeddings in.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from array import array
from collections.abc import Mapping

ENV_EMBEDDINGS = "SPORFAVN_EMBEDDINGS"
ENV_OLLAMA_URL = "SPORFAVN_OLLAMA_URL"
ENV_EMBED_MODEL = "SPORFAVN_EMBED_MODEL"
DEFAULT_URL = "http://localhost:11434"
DEFAULT_MODEL = "nomic-embed-text"
_BATCH = 32
# Semantic hits below this cosine similarity are noise.
_MIN_COSINE = 0.5
# Reciprocal rank fusion constant; 60 is the usual choice.
_RRF_K = 60


class Embedder:
    def __init__(self, url: str = DEFAULT_URL, model: str = DEFAULT_MODEL, timeout: float = 10) -> None:
        self.url = url.rstrip("/")
        self.model = model
        self.timeout = timeout

    @classmethod
    def from_env(cls) -> Embedder | None:
        if os.environ.get(ENV_EMBEDDINGS, "").strip().lower() != "ollama":
            return None
        return cls(os.environ.get(ENV_OLLAMA_URL) or DEFAULT_URL, os.environ.get(ENV_EMBED_MODEL) or DEFAULT_MODEL)

    def embed(self, texts: list[str], query: bool = False) -> list[list[float]] | None:
        """Vectors for the texts, or None if Ollama does not respond."""
        # nomic-embed-text is trained with these prefixes.
        prefix = "search_query: " if query else "search_document: "
        body = json.dumps({"model": self.model, "input": [prefix + t for t in texts]}).encode()
        request = urllib.request.Request(
            f"{self.url}/api/embed", data=body, headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                vectors = json.load(response).get("embeddings")
        except (OSError, urllib.error.URLError, ValueError) as exc:
            print(f"sporfavn: Ollama did not respond ({exc}); using full text only", file=sys.stderr)
            return None
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            return None
        return vectors


def pack(vector: list[float]) -> bytes:
    return array("f", vector).tobytes()


def unpack(blob: bytes) -> array:
    out = array("f")
    out.frombytes(blob)
    return out


def cosine(a: list[float] | array, b: list[float] | array) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


class VectorCache:
    """Embeddings in the index's `vectors` table, keyed by a hash of the text they were made from."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db

    def load(self) -> dict[str, tuple[str, array]]:
        return {row[0]: (row[1], unpack(row[2])) for row in self.db.execute("SELECT id, hash, vec FROM vectors")}

    def store(self, note_id: str, digest: str, vector: list[float]) -> None:
        self.db.execute("INSERT OR REPLACE INTO vectors (id, hash, vec) VALUES (?, ?, ?)", (note_id, digest, pack(vector)))


class HybridRanker:
    def __init__(self, embedder: Embedder) -> None:
        self.embedder = embedder

    @classmethod
    def from_env(cls) -> HybridRanker | None:
        embedder = Embedder.from_env()
        return cls(embedder) if embedder else None

    def rank(self, query: str, ranked: list[str], texts: Mapping[str, str], cache: VectorCache) -> list[str] | None:
        """Merge the full-text order (`ranked`) with semantic matches among `texts` (id -> text).

        Returns the fused order of note IDs, or None if the query could not be embedded.
        Notes whose text changed are re-embedded and cached; if that fails, the rest still count.
        """
        query_vec = self.embedder.embed([query], query=True)
        if not query_vec:
            return None
        cached = cache.load()
        vectors: dict[str, list[float] | array] = {}
        stale: list[tuple[str, str]] = []
        for note_id, text in texts.items():
            digest = hashlib.sha256(text.encode()).hexdigest()
            hit = cached.get(note_id)
            if hit and hit[0] == digest:
                vectors[note_id] = hit[1]
            else:
                stale.append((note_id, digest))
        for start in range(0, len(stale), _BATCH):
            batch = stale[start : start + _BATCH]
            fresh = self.embedder.embed([texts[note_id] for note_id, _ in batch])
            if fresh is None:
                break
            for (note_id, digest), vec in zip(batch, fresh, strict=True):
                cache.store(note_id, digest, vec)
                vectors[note_id] = vec
        scored = sorted(((cosine(query_vec[0], vec), note_id) for note_id, vec in vectors.items()), reverse=True)
        semantic = [note_id for score, note_id in scored if score >= _MIN_COSINE]
        scores: dict[str, float] = {}
        for order in (ranked, semantic):
            for rank, note_id in enumerate(order):
                scores[note_id] = scores.get(note_id, 0.0) + 1 / (_RRF_K + rank + 1)
        merged = list(dict.fromkeys([*ranked, *semantic]))
        return sorted(merged, key=lambda note_id: -scores[note_id])  # stable: ties keep full-text order
