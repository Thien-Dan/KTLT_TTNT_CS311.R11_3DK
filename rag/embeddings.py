"""Opt-in CPU MiniLM embeddings from local model cache; no API or network needed."""

from collections.abc import Callable
from functools import lru_cache

Embedder = Callable[[list[str]], list[list[float]]]


@lru_cache(maxsize=2)
def _cached_model(model_class, model_name):
    return model_class(model_name, device='cpu', local_files_only=True)


def load_minilm_embedder(model_name: str = "paraphrase-multilingual-MiniLM-L12-v2") -> Embedder | None:
    """Load a *cached* model; use BM25 if dependencies or model files are missing.

    Install sentence-transformers and download the model separately before
    enabling this option. The loader never downloads weights during reviews.
    """
    try:
        from sentence_transformers import SentenceTransformer

        model = _cached_model(SentenceTransformer, model_name)
    except (ImportError, OSError, RuntimeError, TypeError, ValueError):
        # Missing package, missing cached weights, unsupported library options.
        return None

    def encode(texts: list[str]) -> list[list[float]]:
        vectors = model.encode(texts, convert_to_numpy=True, show_progress_bar=False)
        return vectors.tolist()

    return encode
