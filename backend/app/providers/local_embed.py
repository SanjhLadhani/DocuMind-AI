"""Small local embedding model (all-MiniLM-L6-v2, 384-d) via fastembed / ONNX Runtime.

No PyTorch, no GPU, no API quota: about 90 MB on disk and a few hundred MB of RAM. The model is downloaded once into
FASTEMBED_CACHE_PATH (a docker volume) and loaded lazily on first use.
"""
from __future__ import annotations

import math
import threading

_model = None
_lock = threading.Lock()


def _load(name: str):
    global _model
    with _lock:
        if _model is None:
            from fastembed import TextEmbedding

            _model = TextEmbedding(model_name=name)
        return _model


def embed(texts: list[str], model_name: str, batch_size: int = 32) -> list[list[float]]:
    m = _load(model_name)
    out: list[list[float]] = []
    for v in m.embed(texts, batch_size=batch_size):
        vec = [float(x) for x in v]
        n = math.sqrt(sum(x * x for x in vec)) or 1.0
        out.append([x / n for x in vec])
    return out
