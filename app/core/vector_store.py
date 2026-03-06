"""RAG vector store abstraction: query by vector, return point-like results (id, score, payload)."""

from __future__ import annotations

import logging
from typing import Any, Protocol, runtime_checkable

from app.core.config import Settings

logger = logging.getLogger(__name__)


@runtime_checkable
class RAGVectorStore(Protocol):
    """Protocol for RAG document retrieval: query by vector, return list of points with id, score, payload."""

    def query(self, query_vector: list[float], limit: int) -> list[Any]:
        """Return points (each with .id, .score, .payload) sorted by score descending."""
        ...


class QdrantVectorStore:
    """RAG vector store backed by Qdrant. Uses QDRANT_COLLECTION_NAME."""

    def __init__(self, settings: Settings, qdrant_client: Any) -> None:
        self._settings = settings
        self._client = qdrant_client

    def query(self, query_vector: list[float], limit: int) -> list[Any]:
        response = self._client.query_points(
            collection_name=self._settings.QDRANT_COLLECTION_NAME,
            query=query_vector,
            limit=limit,
            with_payload=True,
        )
        return list(response.points or [])


def _pinecone_match_to_point(match: Any) -> Any:
    """Convert a Pinecone match to a point-like object with .id, .score, .payload."""
    score = getattr(match, "score", None)
    if score is None:
        score = 0.0
    payload = getattr(match, "metadata", None) or {}
    point_id = getattr(match, "id", None) or ""
    return _PointLike(id=point_id, score=float(score), payload=payload)


class _PointLike:
    """Minimal point shape for RAG: id, score, payload (build_retrieval_metadata / build_context)."""

    __slots__ = ("id", "score", "payload")

    def __init__(self, id: Any, score: float, payload: dict) -> None:
        self.id = id
        self.score = score
        self.payload = payload


class PineconeVectorStore:
    """RAG vector store backed by Pinecone. Uses PINECONE_NAMESPACE (default 'rag')."""

    def __init__(self, settings: Settings, index: Any) -> None:
        self._settings = settings
        self._index = index

    def query(self, query_vector: list[float], limit: int) -> list[Any]:
        namespace = self._settings.PINECONE_NAMESPACE
        response = self._index.query(
            namespace=namespace,
            vector=query_vector,
            top_k=limit,
            include_metadata=True,
        )
        matches = getattr(response, "matches", None) or []
        return [_pinecone_match_to_point(m) for m in matches]


def create_pinecone_vector_store(settings: Settings) -> PineconeVectorStore:
    """Create a Pinecone-backed RAG vector store. Uses PINECONE_API_KEY, PINECONE_INDEX_NAME, PINECONE_NAMESPACE."""
    if not (settings.PINECONE_API_KEY or "").strip():
        raise ValueError("PINECONE_API_KEY is required when ISQDRANTDB is False")
    try:
        from pinecone import Pinecone
    except ImportError as e:
        raise ImportError("Install pinecone: pip install pinecone. Set PINECONE_API_KEY when using Pinecone for RAG.") from e
    pc = Pinecone(api_key=settings.PINECONE_API_KEY)
    index = pc.Index(settings.PINECONE_INDEX_NAME)
    return PineconeVectorStore(settings, index)
