#!/usr/bin/env python3
"""
Load all documents from data/Pdfs1, embed with OpenAI text-embedding-3-small (1536),
and index into Pinecone index oasis-halo-vector-store, namespace "rag".
Standalone script: no changes to existing load_pdf_rag.py or app code.
"""

import argparse
import logging
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

from docx import Document as DocxDocument
from langchain_community.document_loaders import PyPDFLoader
from langchain_core.documents import Document

# -----------------------------------------------------------------------------
# Constants (plan: index oasis-halo-vector-store, namespace rag, dim 1536)
# -----------------------------------------------------------------------------
INDEX_NAME = "oasis-halo-vector-store"
NAMESPACE = "rag"
EMBED_DIM = 1536
EMBED_MODEL = "text-embedding-3-small"
DATA_DIR_DEFAULT = PROJECT_ROOT / "data" / "Pdfs1"
BATCH_EMBED_SIZE = 100
BATCH_UPSERT_SIZE = 100
CHUNK_SIZE = 600
CHUNK_OVERLAP = 80

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


# -----------------------------------------------------------------------------
# Document loading (in-script only; no import from load_pdf_rag)
# -----------------------------------------------------------------------------
def _load_docx(path: Path) -> list[Document]:
    doc = DocxDocument(path)
    parts = []
    for p in doc.paragraphs:
        if p.text.strip():
            parts.append(p.text.strip())
    for table in doc.tables:
        for row in table.rows:
            row_text = " | ".join(
                cell.text.strip() for cell in row.cells if cell.text.strip()
            )
            if row_text:
                parts.append(row_text)
    full_text = "\n".join(parts)
    return [Document(page_content=full_text, metadata={"source": str(path)})]


def load_document(path: Path) -> list[Document]:
    if path.suffix.lower() == ".pdf":
        return PyPDFLoader(str(path)).load()
    if path.suffix.lower() == ".docx":
        return _load_docx(path)
    raise ValueError(f"Unsupported file: {path.suffix}")


# -----------------------------------------------------------------------------
# Chunking (fixed-size with overlap, in-script only)
# -----------------------------------------------------------------------------
def chunk_text(text: str, chunk_size: int, overlap: int) -> list[str]:
    if not text or len(text.strip()) < chunk_size:
        return [text.strip()] if text.strip() else []
    chunks = []
    start = 0
    text = text.strip()
    while start < len(text):
        end = start + chunk_size
        chunk = text[start:end]
        if not chunk.strip():
            start = end - overlap
            continue
        chunks.append(chunk)
        start = end - overlap
    return chunks


def chunk_documents(
    docs: list[Document], source: str, filename: str
) -> list[dict]:
    now = datetime.now(timezone.utc).isoformat()
    out = []
    for doc in docs:
        text = doc.page_content.strip()
        if not text:
            continue
        for i, content in enumerate(
            chunk_text(text, CHUNK_SIZE, CHUNK_OVERLAP)
        ):
            if len(content) < 30:
                continue
            out.append({
                "id": str(uuid.uuid4()),
                "content": content,
                "metadata": {
                    "source": source,
                    "filename": filename,
                    "chunk_index": i,
                    "indexed_at": now,
                    "title": content[:80].replace("\n", " "),
                },
            })
    return out


# -----------------------------------------------------------------------------
# OpenAI embeddings (batched)
# -----------------------------------------------------------------------------
def get_openai_client():
    try:
        from openai import OpenAI
    except ImportError as e:
        raise ImportError(
            "Install openai: pip install openai. Set OPENAI_API_KEY."
        ) from e
    key = "OPENAI_KEY_REDACTED"
    if not key:
        raise ValueError("OPENAI_API_KEY environment variable is required")
    return OpenAI(api_key=key)


def embed_batch(client, texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    resp = client.embeddings.create(
        input=texts,
        model=EMBED_MODEL,
        dimensions=EMBED_DIM,
    )
    return [d.embedding for d in resp.data]


def embed_all(client, texts: list[str]) -> list[list[float]]:
    vectors = []
    for i in range(0, len(texts), BATCH_EMBED_SIZE):
        batch = texts[i : i + BATCH_EMBED_SIZE]
        vectors.extend(embed_batch(client, batch))
        logger.info("Embedded %d / %d chunks", min(i + BATCH_EMBED_SIZE, len(texts)), len(texts))
    return vectors


# -----------------------------------------------------------------------------
# Pinecone (ensure index, upsert in namespace "rag")
# -----------------------------------------------------------------------------
def get_pinecone_index(index_name: str, recreate: bool = False):
    try:
        from pinecone import (
            Pinecone,
            ServerlessSpec,
            CloudProvider,
            AwsRegion,
            Metric,
        )
    except ImportError as e:
        raise ImportError(
            "Install pinecone: pip install pinecone. Set PINECONE_API_KEY."
        ) from e
    key = "pcsk_5wkXkz_6hh7RcDcy6mSm5sQdPvhb3tRNnfa5fzcvxAnPMkvEwFcNQBJfVTm9y7uKvzyveA"
    if not key:
        raise ValueError("PINECONE_API_KEY environment variable is required")

    pc = Pinecone(api_key=key)
    try:
        existing = list(pc.list_indexes().names())
    except AttributeError:
        existing = [idx.name for idx in pc.list_indexes()]

    if index_name in existing and recreate:
        logger.info("Deleting existing index %s (--recreate)", index_name)
        pc.delete_index(index_name)
        existing = [n for n in existing if n != index_name]

    if index_name not in existing:
        logger.info("Creating index %s (dim=%s, metric=cosine)", index_name, EMBED_DIM)
        pc.create_index(
            name=index_name,
            dimension=EMBED_DIM,
            metric=Metric.COSINE,
            spec=ServerlessSpec(
                cloud=CloudProvider.AWS,
                region=AwsRegion.US_EAST_1,
            ),
        )

    return pc.Index(index_name)


def upsert_chunks(index, chunks: list[dict], vectors: list[list[float]]) -> None:
    for i in range(0, len(chunks), BATCH_UPSERT_SIZE):
        batch_chunks = chunks[i : i + BATCH_UPSERT_SIZE]
        batch_vectors = vectors[i : i + BATCH_UPSERT_SIZE]
        records = []
        for c, vec in zip(batch_chunks, batch_vectors):
            meta = {k: (v if isinstance(v, (str, int, float, bool)) else str(v)) for k, v in c["metadata"].items()}
            meta["content"] = c["content"]
            records.append({
                "id": c["id"],
                "values": vec,
                "metadata": meta,
            })
        index.upsert(vectors=records, namespace=NAMESPACE)
        logger.info("Upserted %d vectors to namespace %s", len(records), NAMESPACE)


# -----------------------------------------------------------------------------
# Main
# -----------------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(
        description="Load Pdfs1 docs → OpenAI embeddings → Pinecone (oasis-halo-vector-store, namespace rag)"
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DATA_DIR_DEFAULT,
        help=f"Directory with PDF/DOCX files (default: {DATA_DIR_DEFAULT})",
    )
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="Delete and recreate the Pinecone index before upserting",
    )
    args = parser.parse_args()

    data_dir = args.data_dir if args.data_dir.is_absolute() else PROJECT_ROOT / args.data_dir
    if not data_dir.is_dir():
        logger.error("Data directory not found: %s", data_dir)
        sys.exit(1)

    files = list(data_dir.glob("*.pdf")) + list(data_dir.glob("*.docx"))
    if not files:
        logger.warning("No PDF or DOCX files in %s", data_dir)
        return

    logger.info("Loading and chunking %d files from %s", len(files), data_dir)
    all_chunks = []
    for path in files:
        docs = load_document(path)
        chunks = chunk_documents(docs, str(path), path.name)
        all_chunks.extend(chunks)
        logger.info("  %s: %d chunks", path.name, len(chunks))

    if not all_chunks:
        logger.warning("No chunks produced; exiting")
        return

    texts = [c["content"] for c in all_chunks]
    logger.info("Embedding %d chunks with OpenAI %s (dim=%d)", len(texts), EMBED_MODEL, EMBED_DIM)
    openai_client = get_openai_client()
    vectors = embed_all(openai_client, texts)

    logger.info("Connecting to Pinecone index %s", INDEX_NAME)
    index = get_pinecone_index(INDEX_NAME, recreate=args.recreate)
    upsert_chunks(index, all_chunks, vectors)

    logger.info("DONE — %d chunks indexed to %s namespace %s", len(all_chunks), INDEX_NAME, NAMESPACE)


if __name__ == "__main__":
    main()
