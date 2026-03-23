"""Async embedding client for query-time vectors (same API as scripts/load_pdf_rag.py)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from app.core.config import Settings

logger = logging.getLogger(__name__)

EMBED_TIMEOUT = 60.0
_shared_embed_client: httpx.AsyncClient | None = None
_shared_embed_client_lock = asyncio.Lock()


async def _get_shared_embed_client() -> httpx.AsyncClient:
    global _shared_embed_client
    if _shared_embed_client is None or _shared_embed_client.is_closed:
        async with _shared_embed_client_lock:
            if _shared_embed_client is None or _shared_embed_client.is_closed:
                _shared_embed_client = httpx.AsyncClient(timeout=EMBED_TIMEOUT)
    return _shared_embed_client


async def close_embedding_http_client() -> None:
    global _shared_embed_client
    if _shared_embed_client is not None and not _shared_embed_client.is_closed:
        await _shared_embed_client.aclose()
    _shared_embed_client = None


def _parse_embedding_response(data: dict[str, Any], texts_count: int) -> list[list[float]]:
    """Parse embedding API response; support embedding, embeddings, or data[].embedding."""
    if "embedding" in data:
        emb = data["embedding"]
        return emb if isinstance(emb[0], list) else [emb]
    if "embeddings" in data:
        return data["embeddings"]
    if "data" in data:
        return [d["embedding"] for d in data["data"]]
    if isinstance(data, list):
        return data
    raise ValueError(f"Unknown embedding API response: {list(data.keys())}")


async def embed_query(embedding_url: str, query: str) -> list[float]:
    """Embed a single query string. Returns a vector (list of floats).

    Uses the same API contract as scripts/load_pdf_rag.py: POST with {"text": [query]}.
    """
    url = embedding_url.rstrip("/")
    client = await _get_shared_embed_client()
    response = await client.post(url, json={"text": [query]})
    response.raise_for_status()
    data = response.json()

    vectors = _parse_embedding_response(data, 1)
    if not vectors:
        raise ValueError("Embedding API returned no vector")
    return vectors[0]


async def embed_query_openai(api_key: str, model: str, dimensions: int, query: str) -> list[float]:
    """Embed a single query using OpenAI embeddings API (e.g. for Pinecone index)."""
    if not (api_key or "").strip():
        raise ValueError("OPENAI_API_KEY is required for Pinecone query embeddings")
    try:
        from openai import AsyncOpenAI
    except ImportError as e:
        raise ImportError("Install openai: pip install openai. Required for Pinecone RAG embeddings.") from e
    client = AsyncOpenAI(api_key=api_key)
    resp = await client.embeddings.create(input=[query], model=model, dimensions=dimensions)
    if not resp.data or not resp.data[0].embedding:
        raise ValueError("OpenAI embedding API returned no vector")
    return resp.data[0].embedding


async def embed_query_for_rag(settings: Settings, query: str) -> list[float]:
    """Embed a query for RAG: use OpenAI (model/dim matching Pinecone index) when ISQDRANTDB is False, else EMBEDDING_URL."""
    if getattr(settings, "ISQDRANTDB", True):
        return await embed_query(settings.EMBEDDING_URL, query)
    return await embed_query_openai(
        settings.OPENAI_API_KEY,
        settings.PINECONE_EMBEDDING_MODEL,
        settings.PINECONE_EMBEDDING_DIMENSION,
        query,
    )


async def embed_batch(embedding_url: str, texts: list[str]) -> list[list[float]]:
    """Embed multiple texts. Returns list of vectors."""
    if not texts:
        return []
    url = embedding_url.rstrip("/")
    client = await _get_shared_embed_client()
    response = await client.post(url, json={"text": texts})
    response.raise_for_status()
    data = response.json()
    return _parse_embedding_response(data, len(texts))
