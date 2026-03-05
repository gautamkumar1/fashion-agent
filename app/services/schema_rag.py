"""RAG-based schema retrieval for SQL Agent API.

Uses Qdrant when ISQDRANTDB=True (sql-agent collection) or Pinecone when
ISQDRANTDB=False (namespace "sql" only). No fallback to schema_loader.
"""

import logging
from typing import Any, List

from qdrant_client import QdrantClient

from app.core.config import Settings, get_settings
from app.core.embeddings import embed_query, embed_query_openai

logger = logging.getLogger(__name__)

SQL_AGENT_COLLECTION = "sql-agent"
PINECONE_SQL_NAMESPACE = "sql"
DEFAULT_TOP_K = 10


class SchemaRAGError(Exception):
    """Raised when schema RAG retrieval fails."""
    pass


def _build_context_from_results(results: List[Any]) -> str:
    """Extract and deduplicate content from search results (Qdrant or Pinecone)."""
    parts = []
    seen: set[str] = set()
    for idx, hit in enumerate(results):
        payload = getattr(hit, "payload", None) or getattr(hit, "metadata", None) or {}
        content = payload.get("content")
        score = getattr(hit, "score", 0.0)
        chunk_type = payload.get("type", "unknown")

        logger.info(
            "Schema RAG: Hit %d - score=%.4f, type=%s, content_len=%d",
            idx + 1, score, chunk_type, len(content) if content else 0,
        )

        if content and content.strip() and content not in seen:
            seen.add(content)
            parts.append(content.strip())

    if not parts:
        raise SchemaRAGError("All retrieved chunks were empty or duplicates")

    context = "\n\n---\n\n".join(parts)
    logger.info("Schema RAG: Successfully retrieved %d unique chunks (%d chars total)", len(parts), len(context))
    return (
        "Relevant schema context (retrieved by semantic similarity to your question):\n\n"
        + context
        + "\n\nUse ONLY the tables and columns described above. If something is missing, infer from the names."
    )


async def _retrieve_from_qdrant(
    query: str,
    settings: Settings,
    qdrant: QdrantClient,
    top_k: int,
) -> str:
    """Retrieve schema context from Qdrant sql-agent collection."""
    logger.info("Schema RAG: Using Qdrant (collection=%s)", SQL_AGENT_COLLECTION)

    try:
        logger.info("Schema RAG: Checking if collection '%s' exists in Qdrant", SQL_AGENT_COLLECTION)
        collections = qdrant.get_collections().collections
        collection_names = [c.name for c in collections]
        logger.info("Schema RAG: Available collections: %s", collection_names)

        if not any(c.name == SQL_AGENT_COLLECTION for c in collections):
            raise SchemaRAGError(
                f"Collection '{SQL_AGENT_COLLECTION}' not found in Qdrant. "
                f"Run 'python scripts/load_sql_schema_embeddings.py' to populate it."
            )
        logger.info("Schema RAG: Collection '%s' found", SQL_AGENT_COLLECTION)
    except SchemaRAGError:
        raise
    except Exception as e:
        raise SchemaRAGError(f"Failed to list Qdrant collections: {e}") from e

    try:
        logger.info("Schema RAG: Embedding query via %s", settings.EMBEDDING_URL)
        query_vector = await embed_query(settings.EMBEDDING_URL, query)
        logger.info("Schema RAG: Query embedded successfully (dim=%d)", len(query_vector))
    except Exception as e:
        raise SchemaRAGError(
            f"Embedding service failed at {settings.EMBEDDING_URL}: {e}. "
            "Make sure the embedding service is running."
        ) from e

    try:
        logger.info("Schema RAG: Searching Qdrant collection '%s' for top %d matches", SQL_AGENT_COLLECTION, top_k)
        response = qdrant.query_points(
            collection_name=SQL_AGENT_COLLECTION,
            query=query_vector,
            limit=top_k,
            with_payload=True,
        )
        results = response.points if hasattr(response, "points") else response
        logger.info("Schema RAG: Qdrant search returned %d results", len(results))
    except Exception as e:
        raise SchemaRAGError(f"Qdrant search failed: {e}") from e

    if not results:
        raise SchemaRAGError(
            f"No schema chunks found for query. The collection may be empty. "
            f"Run 'python scripts/load_sql_schema_embeddings.py' to populate it."
        )

    return _build_context_from_results(results)


async def _retrieve_from_pinecone(
    query: str,
    settings: Settings,
    top_k: int,
) -> str:
    """Retrieve schema context from Pinecone index, namespace 'sql' only."""
    logger.info("Schema RAG: Using Pinecone (index=%s, namespace=%s)", settings.PINECONE_INDEX_NAME, PINECONE_SQL_NAMESPACE)

    if not (getattr(settings, "PINECONE_API_KEY") or "").strip():
        raise SchemaRAGError("PINECONE_API_KEY is required when ISQDRANTDB is False for schema retrieval")
    if not (getattr(settings, "OPENAI_API_KEY") or "").strip():
        raise SchemaRAGError("OPENAI_API_KEY is required for Pinecone schema embeddings")

    try:
        from pinecone import Pinecone
    except ImportError as e:
        raise SchemaRAGError(
            "Pinecone is not installed. pip install pinecone. Required when ISQDRANTDB is False for schema RAG."
        ) from e

    pc = Pinecone(api_key=settings.PINECONE_API_KEY)
    index = pc.Index(settings.PINECONE_INDEX_NAME)

    try:
        logger.info(
            "Schema RAG: Embedding query via OpenAI %s (dim=%d)",
            settings.PINECONE_EMBEDDING_MODEL,
            settings.PINECONE_EMBEDDING_DIMENSION,
        )
        query_vector = await embed_query_openai(
            settings.OPENAI_API_KEY,
            settings.PINECONE_EMBEDDING_MODEL,
            settings.PINECONE_EMBEDDING_DIMENSION,
            query,
        )
        logger.info("Schema RAG: Query embedded successfully (dim=%d)", len(query_vector))
    except Exception as e:
        raise SchemaRAGError(f"OpenAI embedding failed for Pinecone schema RAG: {e}") from e

    try:
        logger.info("Schema RAG: Searching Pinecone namespace '%s' for top %d matches", PINECONE_SQL_NAMESPACE, top_k)
        response = index.query(
            namespace=PINECONE_SQL_NAMESPACE,
            vector=query_vector,
            top_k=top_k,
            include_metadata=True,
        )
        matches = getattr(response, "matches", None) or []
        logger.info("Schema RAG: Pinecone search returned %d results", len(matches))
    except Exception as e:
        raise SchemaRAGError(f"Pinecone schema search failed: {e}") from e

    if not matches:
        raise SchemaRAGError(
            f"No schema chunks found for query in Pinecone namespace '{PINECONE_SQL_NAMESPACE}'. "
            f"Run 'python scripts/load_sql_schema_pinecone.py' to populate it."
        )

    # Normalize to point-like (metadata -> payload for _build_context_from_results)
    class _PineconePoint:
        def __init__(self, m: Any) -> None:
            self.payload = getattr(m, "metadata", None) or {}
            self.score = getattr(m, "score", None) or 0.0

    results = [_PineconePoint(m) for m in matches]
    return _build_context_from_results(results)


async def retrieve_schema_context(
    query: str,
    settings: Settings,
    qdrant: QdrantClient,
    top_k: int = DEFAULT_TOP_K,
) -> str:
    """
    Retrieve relevant schema context for a user query.

    - When ISQDRANTDB is True: uses Qdrant sql-agent collection.
    - When ISQDRANTDB is False: uses Pinecone index, namespace "sql" only.

    Raises SchemaRAGError on missing collection/index, embedding failure, or no results.
    """
    logger.info("Schema RAG: Starting retrieval for query: %s (top_k=%d)", query[:100], top_k)

    if getattr(settings, "ISQDRANTDB", True):
        logger.info("Schema RAG: Vector DB = Qdrant")
        return await _retrieve_from_qdrant(query, settings, qdrant, top_k)

    logger.info("Schema RAG: Vector DB = Pinecone (namespace=%s only)", PINECONE_SQL_NAMESPACE)
    return await _retrieve_from_pinecone(query, settings, top_k)
