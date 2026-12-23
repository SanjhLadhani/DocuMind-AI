"""ChromaDB access. One collection per chunk kind, versioned by embedding model + dimension."""
from __future__ import annotations

import re
import threading

import chromadb

from app.core.config import get_settings

_client = None
_lock = threading.Lock()
KINDS = ("text", "table", "figure")


def client():
    global _client
    with _lock:
        if _client is None:
            s = get_settings()
            _client = chromadb.HttpClient(host=s.chroma_host, port=s.chroma_port)
        return _client


def model_tag() -> str:
    s = get_settings()
    base = s.embedding_model if s.embedding_provider != "hash" else "hash"
    return re.sub(r"[^a-zA-Z0-9]+", "-", f"{base}-{s.embedding_dim}").strip("-")


def collection_name(kind: str) -> str:
    return f"documind_{kind}_{model_tag()}_v1"[:63]


def collection(kind: str):
    return client().get_or_create_collection(collection_name(kind), metadata={"hnsw:space": "cosine"})


def upsert(kind: str, ids: list[str], embeddings: list[list[float]], metadatas: list[dict]) -> None:
    if ids:
        collection(kind).upsert(ids=ids, embeddings=embeddings, metadatas=metadatas)


def get_embeddings(kind: str, ids: list[str]) -> dict[str, list[float]]:
    if not ids:
        return {}
    r = collection(kind).get(ids=ids, include=["embeddings"])
    out = {}
    embs = r.get("embeddings")
    if embs is None:
        return out
    for i, e in zip(r["ids"], embs):
        out[i] = [float(x) for x in e]
    return out


def query(kind: str, embedding: list[float], n: int, where: dict | None) -> list[tuple[str, float]]:
    col = collection(kind)
    try:
        r = col.query(query_embeddings=[embedding], n_results=n, where=where, include=["distances"])
    except Exception as e:  # empty collection / filter matches nothing
        if "no" in str(e).lower() and "results" in str(e).lower():
            return []
        raise
    ids = r["ids"][0] if r.get("ids") else []
    dists = r["distances"][0] if r.get("distances") else []
    return list(zip(ids, dists))


def delete_version(version_id: str) -> None:
    for kind in KINDS:
        try:
            collection(kind).delete(where={"version_id": version_id})
        except Exception:
            pass


def delete_ids(kind: str, ids: list[str]) -> None:
    if ids:
        collection(kind).delete(ids=ids)
