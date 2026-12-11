"""A local, keyless `Embedder`: signed feature hashing of word unigrams and bigrams, L2-normalised.

Used when VOYAGE_API_KEY is empty, so the agent and its benchmark run without a Voyage account. It is lexical, not
semantic: two errors score high only when they share wording, so it finds fewer cross-OS matches than Voyage does.
"""

from __future__ import annotations

import hashlib
import math
import re

from dayone.config import Settings

WORD = re.compile(r"[a-z][a-z0-9_.+-]*")
HASH_BYTES = 8


class HashedEmbedder:
    def __init__(self, settings: Settings) -> None:
        self._dimensions = settings.embedding_dimensions

    def embed(self, texts: list[str], input_type: str) -> list[list[float]]:
        return [self._vector(text) for text in texts]  # input_type only matters to learned models

    def _vector(self, text: str) -> list[float]:
        words = WORD.findall(text.lower())
        vector = [0.0] * self._dimensions
        for feature in [*words, *(f"{a} {b}" for a, b in zip(words, words[1:]))]:
            digest = int.from_bytes(hashlib.blake2b(feature.encode(), digest_size=HASH_BYTES).digest(), "big")
            vector[digest % self._dimensions] += 1.0 if digest >> 63 else -1.0
        norm = math.sqrt(sum(value * value for value in vector))
        # An empty text has no features; any unit vector keeps Atlas's cosine defined.
        return [value / norm for value in vector] if norm else [1.0] + [0.0] * (self._dimensions - 1)
