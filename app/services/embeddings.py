import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from typing import TYPE_CHECKING

import numpy as np
from numpy.typing import NDArray

from app.config import EMBEDDING_DIMENSION, settings

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer


class EmbeddingError(RuntimeError):
    pass


class ModelInitializationError(EmbeddingError):
    pass


def prepare_issue_text(
    title: str, body: str | None, tokenizer, token_limit: int
) -> str:
    title = " ".join(title.split())
    body = " ".join((body or "").split())
    text = "\n".join(part for part in (title, body) if part)
    budget = token_limit - tokenizer.num_special_tokens_to_add(pair=False)
    if budget < 1:
        raise EmbeddingError("Model token limit cannot accommodate input text")
    # Slice the original text at a word-piece boundary to preserve punctuation
    # and code identifiers that decoding token IDs could change.
    tokens = tokenizer(
        text,
        add_special_tokens=False,
        truncation=True,
        max_length=budget,
        return_offsets_mapping=True,
    )
    offsets = tokens["offset_mapping"]
    return text[: offsets[-1][1]] if offsets else ""


def normalize_vector(vector) -> NDArray[np.float32]:
    values = np.asarray(vector, dtype=np.float32)
    if values.shape != (EMBEDDING_DIMENSION,) or not np.isfinite(values).all():
        raise EmbeddingError(f"Expected {EMBEDDING_DIMENSION} finite embedding values")
    norm = np.linalg.norm(values.astype(np.float64))
    if norm == 0:
        raise EmbeddingError("Embedding vector has zero norm")
    return (values.astype(np.float64) / norm).astype(np.float32)


class EmbeddingService:
    def __init__(self) -> None:
        self._model: SentenceTransformer | None = None
        self._load_lock = Lock()

    def _get_model(self) -> "SentenceTransformer":
        with self._load_lock:
            if self._model is None:
                try:
                    from sentence_transformers import SentenceTransformer

                    model = SentenceTransformer(
                        settings.EMBEDDING_MODEL,
                        revision=settings.EMBEDDING_MODEL_REVISION,
                        device=settings.EMBEDDING_DEVICE,
                    )
                    if model.get_embedding_dimension() != EMBEDDING_DIMENSION:
                        raise ValueError(
                            f"Model must produce {EMBEDDING_DIMENSION} dimensions"
                        )
                    if not model.tokenizer.is_fast:
                        raise ValueError(
                            "Issue preprocessing requires a fast tokenizer"
                        )
                    model.tokenizer.truncation_side = "right"
                    self._model = model
                except Exception as exc:
                    raise ModelInitializationError(
                        "Could not load the embedding model"
                    ) from exc
            return self._model

    def embed_text(self, text: str) -> NDArray[np.float32]:
        return self.embed_texts([text])[0]

    def embed_texts(self, texts: list[str]) -> list[NDArray[np.float32]]:
        if not texts:
            return []
        return self._encode(self._get_model(), texts)

    def embed_issues(
        self, issues: list[tuple[str, str | None]]
    ) -> list[NDArray[np.float32]]:
        if not issues:
            return []
        model = self._get_model()
        try:
            texts = [
                prepare_issue_text(
                    title, body, model.tokenizer, min(256, model.max_seq_length)
                )
                for title, body in issues
            ]
        except Exception as exc:
            raise EmbeddingError("Could not preprocess issue text") from exc
        return self._encode(model, texts)

    def _encode(
        self, model: "SentenceTransformer", texts: list[str]
    ) -> list[NDArray[np.float32]]:
        if any(not text.strip() for text in texts):
            raise EmbeddingError("Cannot embed empty text")
        try:
            vectors = model.encode(
                texts,
                batch_size=settings.EMBEDDING_INFERENCE_BATCH_SIZE,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
            if len(vectors) != len(texts):
                raise EmbeddingError(
                    "Model returned an unexpected number of embeddings"
                )
            return [normalize_vector(vector) for vector in vectors]
        except EmbeddingError:
            raise
        except Exception as exc:
            raise EmbeddingError("Embedding inference failed") from exc


embedding_service = EmbeddingService()
_inference_executor = ThreadPoolExecutor(
    max_workers=settings.EMBEDDING_CONCURRENCY,
    thread_name_prefix="embedding",
)


async def run_inference(function, *args):
    return await asyncio.get_running_loop().run_in_executor(
        _inference_executor,
        function,
        *args,
    )


async def embed_query(query: str) -> list[float]:
    vector = await run_inference(embedding_service.embed_text, " ".join(query.split()))
    return normalize_vector(vector).tolist()
