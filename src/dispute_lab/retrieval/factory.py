"""Build a retriever by name. Model-based ones need the optional ``ml`` extra."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from .hybrid import DenseRetriever, HybridRetriever, RerankRetriever
from .lexical import Bm25Retriever, Retriever
from .links import LinkedRetriever

ROOT = Path(__file__).resolve().parents[3]
MODEL_CACHE = ROOT / ".data" / "models"
TRAINED_RERANKER = ROOT / "artifacts" / "reranker" / "model"

# Both checkpoints are Apache-2.0. Revisions are pinned so results can be reproduced.
DENSE_MODEL = ("sentence-transformers/all-MiniLM-L6-v2", "1110a243fdf4706b3f48f1d95db1a4f5529b4d41")
RERANKER_MODEL = ("cross-encoder/ms-marco-TinyBERT-L2-v2", "81d1926f67cb8eee2c2be17ca9f793c7c3bd20cc")
THREADS = 2

BASE_RETRIEVERS = ("bm25", "dense", "hybrid", "rerank-pretrained", "rerank-finetuned")
RETRIEVERS = BASE_RETRIEVERS + tuple(f"{name}+links" for name in BASE_RETRIEVERS)
MODEL_FREE_RETRIEVERS = ("bm25", "bm25+links")


class ModelUnavailable(RuntimeError):
    pass


def prepare_model_runtime() -> None:
    """Keep the model cache inside the project and the CPU use modest (this process only)."""
    os.environ.setdefault("HF_HOME", str(MODEL_CACHE))
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    try:
        import sentence_transformers  # noqa: F401
        import torch
    except ImportError as exc:
        raise ModelUnavailable("model retrievers need the optional extra: uv sync --extra ml") from exc
    torch.set_num_threads(THREADS)


@lru_cache(maxsize=1)
def _encoder():
    prepare_model_runtime()
    from sentence_transformers import SentenceTransformer

    name, revision = DENSE_MODEL
    model = SentenceTransformer(name, revision=revision, device="cpu")
    return lambda texts: model.encode(texts, batch_size=16, show_progress_bar=False).tolist()


@lru_cache(maxsize=2)
def pair_scorer(model_path: str, revision: str | None = None):
    prepare_model_runtime()
    from sentence_transformers import CrossEncoder

    model = CrossEncoder(model_path, revision=revision, device="cpu", max_length=96)
    return lambda pairs: [float(s) for s in model.predict(pairs, batch_size=16, show_progress_bar=False)]


def build_retriever(name: str, *, trained_model: Path = TRAINED_RERANKER) -> Retriever:
    if name not in RETRIEVERS:
        raise ValueError(f"unknown retriever {name!r}; choose one of {', '.join(RETRIEVERS)}")
    if name.endswith("+links"):
        return LinkedRetriever(build_retriever(name.removesuffix("+links"), trained_model=trained_model))
    if name == "bm25":
        return Bm25Retriever()
    if name == "dense":
        return DenseRetriever(_encoder())
    if name == "hybrid":
        return HybridRetriever([Bm25Retriever(), DenseRetriever(_encoder())])
    # Both rerankers reorder the same BM25 candidates under the same budget.
    if name == "rerank-pretrained":
        return RerankRetriever(name, Bm25Retriever(), pair_scorer(*RERANKER_MODEL))
    if not trained_model.exists():
        raise ModelUnavailable("no trained reranker found; run: dispute-lab train-reranker")
    return RerankRetriever(name, Bm25Retriever(), pair_scorer(str(trained_model)))
