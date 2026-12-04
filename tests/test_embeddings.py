import os
import re

import numpy as np
import pytest

from app.config import EMBEDDING_DIMENSION, settings
from app.services.embeddings import (
    EmbeddingError,
    EmbeddingService,
    normalize_vector,
    prepare_issue_text,
)


class Tokenizer:
    def num_special_tokens_to_add(self, *, pair):
        assert not pair
        return 2

    def __call__(
        self,
        text,
        *,
        add_special_tokens,
        truncation,
        max_length,
        return_offsets_mapping,
    ):
        assert not add_special_tokens and truncation and return_offsets_mapping
        return {
            "offset_mapping": [m.span() for m in re.finditer(r"\S+", text)][:max_length]
        }


def test_preprocessing_preserves_technical_text_and_prioritizes_title():
    tokenizer = Tokenizer()
    title = "  Fix   HTTP_502 "
    body = " \n trace_id=abc\t foo.bar() " + "noise " * 300
    result = prepare_issue_text(title, body, tokenizer, 256)
    assert result.startswith("Fix HTTP_502\ntrace_id=abc foo.bar()")
    assert len(result.split()) == 254
    assert result == prepare_issue_text(title, body, tokenizer, 256)
    assert prepare_issue_text(title, None, tokenizer, 256) == "Fix HTTP_502"
    assert prepare_issue_text(title, "  ", tokenizer, 256) == "Fix HTTP_502"
    assert (
        prepare_issue_text("title " * 300, "body", tokenizer, 256).split()
        == ["title"] * 254
    )


@pytest.mark.parametrize(
    "vector",
    [
        [],
        [1.0] * 383,
        [0.0] * 384,
        [float("nan")] * 384,
        [float("inf")] * 384,
    ],
)
def test_invalid_vectors_are_rejected(vector):
    with pytest.raises(EmbeddingError):
        normalize_vector(vector)


def test_single_and_batch_embeddings_are_normalized_float32(monkeypatch):
    class Model:
        def encode(self, texts, *, batch_size, convert_to_numpy, show_progress_bar):
            assert batch_size == settings.EMBEDDING_INFERENCE_BATCH_SIZE
            assert convert_to_numpy and not show_progress_bar
            return [[2.0] * EMBEDDING_DIMENSION for _ in texts]

    service = EmbeddingService()
    monkeypatch.setattr(service, "_get_model", Model)
    vectors = service.embed_texts(["Fix crash", "Update docs"])
    assert len(vectors) == 2
    for vector in [service.embed_text("Fix crash"), *vectors]:
        assert vector.shape == (EMBEDDING_DIMENSION,)
        assert vector.dtype == np.float32
        assert np.linalg.norm(vector) == pytest.approx(1)
    with pytest.raises(EmbeddingError, match="empty"):
        service.embed_text(" ")


@pytest.mark.skipif(
    os.getenv("RUN_REAL_EMBEDDING_TEST") != "1", reason="requires model weights"
)
def test_real_model_smoke():
    service = EmbeddingService()
    vectors = service.embed_issues(
        [
            (
                "Compiler segmentation fault",
                "Clang crashes while building C++ templates. " * 300,
            ),
            ("Clang crashes on templates", "Compiler exits with a segmentation fault."),
            ("Improve the color picker", "Add a new blue swatch to the palette."),
        ]
    )
    assert all(vector.shape == (384,) for vector in vectors)
    assert all(np.linalg.norm(vector) == pytest.approx(1) for vector in vectors)
    assert np.dot(vectors[0], vectors[1]) > np.dot(vectors[0], vectors[2])
