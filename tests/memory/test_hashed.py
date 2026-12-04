"""The keyless embedder: deterministic unit vectors whose cosine follows shared wording."""

from __future__ import annotations

import dataclasses
import math

from dayone.config import settings
from dayone.llm.hashed import HashedEmbedder

UBUNTU = "Error: pg_config executable not found. step t_system_package on ubuntu 22.04, apt"
ALPINE = "Error: pg_config executable not found. step t_system_package on alpine 3.20, apk"
OTHER = "sqlite3.OperationalError: no such table: users step t_init_db on ubuntu 22.04, apt"


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def test_vectors_are_unit_length_deterministic_and_lexically_ranked() -> None:
    embedder = HashedEmbedder(settings())
    ubuntu, alpine, other, again = embedder.embed([UBUNTU, ALPINE, OTHER, UBUNTU], "document")
    assert len(ubuntu) == settings().embedding_dimensions
    assert math.isclose(sum(value * value for value in ubuntu), 1.0)
    assert ubuntu == again
    print(f"same error, other OS: {cosine(ubuntu, alpine):.3f}; other error: {cosine(ubuntu, other):.3f}")
    assert cosine(ubuntu, alpine) > cosine(ubuntu, other)


def test_text_without_words_still_embeds_to_a_unit_vector() -> None:
    [vector] = HashedEmbedder(dataclasses.replace(settings(), embedding_dimensions=4)).embed(["123 !!"], "query")
    assert vector == [1.0, 0.0, 0.0, 0.0]
