#!/usr/bin/env python3
"""
Embed SQL schema chunks and store them in Pinecone (namespace "sql").
Uses config for index name, embedding model, dimension, and API keys.
Same schema chunks as load_schema_embeddings.py (Qdrant); target is Pinecone.
"""

import argparse
import logging
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

from app.core.config import get_settings
from app.services.schema_chunker import generate_all_chunks

NAMESPACE_SQL = "sql"
BATCH_EMBED_SIZE = 50
BATCH_UPSERT_SIZE = 100

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


# -----------------------------------------------------------------------------
# Validation
# -----------------------------------------------------------------------------
def validate_settings(settings) -> None:
    if not (getattr(settings, "OPENAI_API_KEY") or "").strip():
        raise ValueError("OPENAI_API_KEY is required for schema embeddings")
    if not (getattr(settings, "PINECONE_API_KEY") or "").strip():
        raise ValueError("PINECONE_API_KEY is required")


# -----------------------------------------------------------------------------
# OpenAI embeddings (batched, config-driven)
# -----------------------------------------------------------------------------
def get_openai_client(api_key: str):
    try:
        from openai import OpenAI
    except ImportError as e:
        raise ImportError("Install openai: pip install openai. Set OPENAI_API_KEY.") from e
    return OpenAI(api_key=api_key)


def embed_batch(client, texts: list[str], model: str, dimensions: int) -> list[list[float]]:
    if not texts:
        return []
    resp = client.embeddings.create(
        input=texts,
        model=model,
        dimensions=dimensions,
    )
    return [d.embedding for d in resp.data]


def embed_all(client, texts: list[str], model: str, dimensions: int) -> list[list[float]]:
    vectors = []
    for i in range(0, len(texts), BATCH_EMBED_SIZE):
        batch = texts[i : i + BATCH_EMBED_SIZE]
        vectors.extend(embed_batch(client, batch, model, dimensions))
        logger.info(
            "Embedded %d / %d chunks",
            min(i + BATCH_EMBED_SIZE, len(texts)),
            len(texts),
        )
    return vectors


# -----------------------------------------------------------------------------
# Pinecone (existing index, namespace "sql")
# -----------------------------------------------------------------------------
def get_pinecone_index(api_key: str, index_name: str):
    try:
        from pinecone import Pinecone
    except ImportError as e:
        raise ImportError(
            "Install pinecone: pip install pinecone. Set PINECONE_API_KEY."
        ) from e
    pc = Pinecone(api_key=api_key)
    return pc.Index(index_name)


def _serialize_metadata(metadata: dict) -> dict:
    """Pinecone metadata: str, int, float, bool, or list of str only."""
    out = {}
    for k, v in metadata.items():
        if isinstance(v, (str, int, float, bool)):
            out[k] = v
        elif isinstance(v, list) and all(isinstance(x, str) for x in v):
            out[k] = v
        else:
            out[k] = str(v)
    return out


def upsert_chunks(index, chunks: list[dict], vectors: list[list[float]], namespace: str) -> None:
    for i in range(0, len(chunks), BATCH_UPSERT_SIZE):
        batch_chunks = chunks[i : i + BATCH_UPSERT_SIZE]
        batch_vectors = vectors[i : i + BATCH_UPSERT_SIZE]
        records = []
        for c, vec in zip(batch_chunks, batch_vectors):
            meta = _serialize_metadata({**c["metadata"], "content": c["content"]})
            records.append({
                "id": c["id"],
                "values": vec,
                "metadata": meta,
            })
        index.upsert(vectors=records, namespace=namespace)
        logger.info("Upserted %d vectors to namespace %s", len(records), namespace)


# -----------------------------------------------------------------------------
# Main
# -----------------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(
        description="Embed SQL schema chunks → OpenAI → Pinecone (namespace sql, config-driven)"
    )
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="Delete all vectors in namespace 'sql' before upserting",
    )
    args = parser.parse_args()

    settings = get_settings()
    validate_settings(settings)

    index_name = settings.PINECONE_INDEX_NAME
    model = settings.PINECONE_EMBEDDING_MODEL
    dimensions = settings.PINECONE_EMBEDDING_DIMENSION

    chunks = generate_all_chunks()
    if not chunks:
        logger.error("No chunks generated from schema chunker")
        sys.exit(1)

    texts = [c["content"] for c in chunks]
    logger.info(
        "Embedding %d chunks with OpenAI %s (dim=%d)",
        len(texts),
        model,
        dimensions,
    )
    client = get_openai_client(settings.OPENAI_API_KEY)
    vectors = embed_all(client, texts, model, dimensions)

    if len(vectors) != len(chunks):
        logger.error("Vector count %d != chunk count %d", len(vectors), len(chunks))
        sys.exit(1)

    logger.info("Connecting to Pinecone index %s", index_name)
    index = get_pinecone_index(settings.PINECONE_API_KEY, index_name)

    if args.recreate:
        logger.info("Deleting all vectors in namespace %s", NAMESPACE_SQL)
        index.delete(delete_all=True, namespace=NAMESPACE_SQL)

    upsert_chunks(index, chunks, vectors, NAMESPACE_SQL)
    logger.info(
        "DONE — %d schema chunks indexed to %s namespace %s",
        len(chunks),
        index_name,
        NAMESPACE_SQL,
    )


if __name__ == "__main__":
    main()
