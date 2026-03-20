"""RAG-based schema retrieval for SQL Agent API.

Uses Qdrant when ISQDRANTDB=True (schema-embeddingV2 collection) or Pinecone when
ISQDRANTDB=False (namespace "sql" only). No fallback to schema_loader.
"""

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List

from qdrant_client import QdrantClient

from app.core.config import Settings
from app.core.embeddings import embed_query, embed_query_openai

logger = logging.getLogger(__name__)

SQL_AGENT_COLLECTION = "schema-embeddingV2"
PINECONE_SQL_NAMESPACE = "sql"
DEFAULT_TOP_K = 10
MAX_BUNDLE_TABLES = 6
SNAPSHOT_PATH = Path(__file__).resolve().parents[2] / "artifacts" / "schema_embedding_v2_snapshot.json"
_snapshot_table_cache: dict[str, dict[str, Any]] | None = None


class SchemaRAGError(Exception):
    """Raised when schema RAG retrieval fails."""
    pass


@dataclass(slots=True)
class SchemaTableBundle:
    qualified_table_name: str
    schema_name: str
    table_name: str
    column_names: list[str] = field(default_factory=list)
    scope_columns: list[str] = field(default_factory=list)
    relationship_tables: list[str] = field(default_factory=list)
    context_sections: list[str] = field(default_factory=list)


@dataclass(slots=True)
class SchemaBundle:
    context: str
    tables: list[SchemaTableBundle] = field(default_factory=list)
    source_tables: list[str] = field(default_factory=list)


def _get_hit_payload(hit: Any) -> dict[str, Any]:
    return getattr(hit, "payload", None) or getattr(hit, "metadata", None) or {}


def _load_snapshot_table_cache() -> dict[str, dict[str, Any]]:
    global _snapshot_table_cache
    if _snapshot_table_cache is not None:
        return _snapshot_table_cache

    if not SNAPSHOT_PATH.exists():
        _snapshot_table_cache = {}
        return _snapshot_table_cache

    try:
        with SNAPSHOT_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        logger.warning("Schema RAG: Failed to load snapshot file %s: %s", SNAPSHOT_PATH, e)
        _snapshot_table_cache = {}
        return _snapshot_table_cache

    tables = data.get("tables") or []
    _snapshot_table_cache = {
        str(table.get("qualified_table_name")): table
        for table in tables
        if table.get("qualified_table_name")
    }
    logger.info("Schema RAG: Loaded %d tables from snapshot fallback", len(_snapshot_table_cache))
    return _snapshot_table_cache


def _format_snapshot_column_line(column: dict[str, Any], primary_key: list[str], foreign_keys: list[dict[str, Any]]) -> str:
    flags = []
    column_name = str(column.get("column_name") or "")
    if column_name in primary_key:
        flags.append("PK")

    fk_targets = []
    for foreign_key in foreign_keys:
        if column_name in (foreign_key.get("column_names") or []):
            fk_targets.append(
                f"{foreign_key.get('ref_schema_name', 'public')}.{foreign_key.get('ref_table_name', 'unknown')}"
            )
    if fk_targets:
        flags.append("FK->" + ",".join(sorted(set(fk_targets))))
    if not column.get("is_nullable", True):
        flags.append("NOT NULL")
    if column.get("is_identity"):
        flags.append("IDENTITY")
    if column.get("is_generated"):
        flags.append("GENERATED")
    if column.get("default_value"):
        flags.append(f"default={column['default_value']}")
    flag_text = f" [{' | '.join(flags)}]" if flags else ""
    comment = column.get("comment")
    comment_text = f" -- {comment}" if comment else ""
    return f"- {column_name}: {column.get('display_type', 'unknown')}{flag_text}{comment_text}"


def _build_snapshot_table_summary(table: dict[str, Any]) -> str:
    qualified_table_name = str(table["qualified_table_name"])
    referenced_tables = sorted(
        {
            f"{foreign_key.get('ref_schema_name', 'public')}.{foreign_key.get('ref_table_name', 'unknown')}"
            for foreign_key in (table.get("foreign_keys_out") or [])
        }
    )
    scope_columns_with_types = _scope_columns_with_types_for_table(table)
    lines = [
        f"Table: {qualified_table_name}",
        f"Table type: {table.get('table_type', 'unknown')}",
        f"Estimated rows: {table.get('estimated_rows', 'unknown') if table.get('estimated_rows') is not None else 'unknown'}",
        f"Column count: {len(table.get('columns') or [])}",
        f"Primary key: {', '.join(table.get('primary_key') or []) if table.get('primary_key') else 'none'}",
        f"Outgoing foreign keys: {len(table.get('foreign_keys_out') or [])}",
        f"Indexes: {len(table.get('indexes') or [])}",
    ]
    if scope_columns_with_types:
        # Format scope columns with their types for clarity
        scope_info = ", ".join(f"{col} ({dtype})" for col, dtype in scope_columns_with_types)
        # Identify UUID-compatible columns for the prompt
        uuid_cols = [col for col, dtype in scope_columns_with_types if "uuid" in dtype.lower() or "text" in dtype.lower()]
        lines.append(f"Ownership/scope columns for WHERE clause: {scope_info}")
        if uuid_cols:
            lines.append(f"Use these columns for UUID user filtering: {', '.join(uuid_cols)}")
    if referenced_tables:
        lines.append("References tables: " + ", ".join(referenced_tables))
    lines.append("Use the exact schema-qualified table and column names shown in metadata and companion chunks.")
    return "\n".join(lines)


def _build_snapshot_column_catalogs(table: dict[str, Any]) -> list[str]:
    qualified_table_name = str(table["qualified_table_name"])
    primary_key = list(table.get("primary_key") or [])
    foreign_keys = list(table.get("foreign_keys_out") or [])
    columns = list(table.get("columns") or [])
    chunks: list[str] = []

    for batch_index, start in enumerate(range(0, len(columns), 20), start=1):
        batch = columns[start : start + 20]
        lines = [
            f"Column catalog for table {qualified_table_name} (chunk {batch_index})",
            f"Columns in this chunk: {len(batch)}",
        ]
        lines.extend(
            _format_snapshot_column_line(column, primary_key, foreign_keys)
            for column in batch
        )
        chunks.append("\n".join(lines))
    return chunks


def _build_snapshot_relationships(table: dict[str, Any]) -> list[str]:
    qualified_table_name = str(table["qualified_table_name"])
    chunks: list[str] = []
    for foreign_key in table.get("foreign_keys_out") or []:
        lines = [
            f"Foreign key relationship from {qualified_table_name}",
            f"Constraint: {foreign_key.get('constraint_name', 'unknown')}",
            "Join pattern:",
            (
                f"{qualified_table_name}({', '.join(foreign_key.get('column_names') or [])}) -> "
                f"{foreign_key.get('ref_schema_name', 'public')}.{foreign_key.get('ref_table_name', 'unknown')}"
                f"({', '.join(foreign_key.get('ref_column_names') or [])})"
            ),
            f"Update rule: {foreign_key.get('update_rule') or 'unknown'}",
            f"Delete rule: {foreign_key.get('delete_rule') or 'unknown'}",
        ]
        chunks.append("\n".join(lines))
    return chunks


def _scope_columns_for_table(table: dict[str, Any]) -> list[str]:
    available_columns = {
        str(column.get("column_name"))
        for column in (table.get("columns") or [])
        if column.get("column_name")
    }
    return [
        column_name
        for column_name in ("user_id", "customer_id", "purchaser_user_id")
        if column_name in available_columns
    ]


def _scope_columns_with_types_for_table(table: dict[str, Any]) -> list[tuple[str, str]]:
    """Return list of (column_name, display_type) for scope columns."""
    columns_by_name = {
        str(column.get("column_name")): str(column.get("display_type") or "unknown")
        for column in (table.get("columns") or [])
        if column.get("column_name")
    }
    result = []
    for column_name in ("user_id", "customer_id", "purchaser_user_id"):
        if column_name in columns_by_name:
            result.append((column_name, columns_by_name[column_name]))
    return result


def _collect_candidate_tables(results: List[Any]) -> list[str]:
    candidate_tables: list[str] = []
    for hit in results:
        payload = _get_hit_payload(hit)

        qualified_table_name = payload.get("qualified_table_name")
        if qualified_table_name:
            normalized = str(qualified_table_name)
            if normalized not in candidate_tables:
                candidate_tables.append(normalized)

        for referenced_table in payload.get("referenced_tables") or []:
            normalized = str(referenced_table)
            if normalized not in candidate_tables:
                candidate_tables.append(normalized)

        ref_schema_name = payload.get("ref_schema_name")
        ref_table_name = payload.get("ref_table_name")
        if ref_schema_name and ref_table_name:
            normalized = f"{ref_schema_name}.{ref_table_name}"
            if normalized not in candidate_tables:
                candidate_tables.append(normalized)

    return candidate_tables[:MAX_BUNDLE_TABLES]


def _tokenize_query(text: str) -> set[str]:
    raw_tokens = re.findall(r"[a-z0-9_]+", (text or "").lower())
    tokens: set[str] = set()
    for token in raw_tokens:
        if len(token) <= 1:
            continue
        tokens.add(token)
        if token.endswith("s") and len(token) > 3:
            tokens.add(token[:-1])
    return tokens


def _table_name_variants(qualified_table_name: str) -> set[str]:
    table_name = qualified_table_name.split(".")[-1].lower()
    variants = {table_name, table_name.replace("_", " ")}
    for piece in table_name.split("_"):
        if piece:
            variants.add(piece)
            if piece.endswith("s") and len(piece) > 3:
                variants.add(piece[:-1])
    if table_name.endswith("s") and len(table_name) > 3:
        variants.add(table_name[:-1])
    return variants


def _select_bundle_tables(results: List[Any], cache: dict[str, dict[str, Any]], query: str) -> list[str]:
    query_tokens = _tokenize_query(query)
    table_scores: dict[str, float] = {}

    for rank, hit in enumerate(results, start=1):
        payload = _get_hit_payload(hit)
        base_score = float(getattr(hit, "score", 0.0) or 0.0)
        rank_bonus = max(0.0, (len(results) - rank + 1) * 0.02)

        qualified_table_name = payload.get("qualified_table_name")
        if qualified_table_name:
            normalized = str(qualified_table_name)
            table_scores[normalized] = table_scores.get(normalized, 0.0) + base_score + rank_bonus

        for referenced_table in payload.get("referenced_tables") or []:
            normalized = str(referenced_table)
            table_scores[normalized] = table_scores.get(normalized, 0.0) + (base_score * 0.45)

        ref_schema_name = payload.get("ref_schema_name")
        ref_table_name = payload.get("ref_table_name")
        if ref_schema_name and ref_table_name:
            normalized = f"{ref_schema_name}.{ref_table_name}"
            table_scores[normalized] = table_scores.get(normalized, 0.0) + (base_score * 0.45)

    for qualified_table_name in list(table_scores.keys()):
        table = cache.get(qualified_table_name)
        if not table:
            continue
        variants = _table_name_variants(qualified_table_name)
        overlap = sum(1 for variant in variants if variant in query_tokens)
        if overlap:
            table_scores[qualified_table_name] += overlap * 2.0
        if _scope_columns_for_table(table):
            table_scores[qualified_table_name] += 0.25

    ranked = sorted(table_scores.items(), key=lambda item: item[1], reverse=True)
    selected = [qualified_table_name for qualified_table_name, _ in ranked if qualified_table_name in cache]
    if not selected:
        selected = [qualified_table_name for qualified_table_name in _collect_candidate_tables(results) if qualified_table_name in cache]
    return selected[:MAX_BUNDLE_TABLES]


def _build_table_bundle(table: dict[str, Any]) -> SchemaTableBundle:
    qualified_table_name = str(table["qualified_table_name"])
    relationship_tables = sorted(
        {
            f"{foreign_key.get('ref_schema_name', 'public')}.{foreign_key.get('ref_table_name', 'unknown')}"
            for foreign_key in (table.get("foreign_keys_out") or [])
        }
    )
    context_sections = [
        _build_snapshot_table_summary(table),
        *_build_snapshot_column_catalogs(table),
        *_build_snapshot_relationships(table),
    ]
    return SchemaTableBundle(
        qualified_table_name=qualified_table_name,
        schema_name=str(table.get("schema_name") or qualified_table_name.split(".", 1)[0]),
        table_name=str(table.get("table_name") or qualified_table_name.split(".", 1)[-1]),
        column_names=[
            str(column.get("column_name"))
            for column in (table.get("columns") or [])
            if column.get("column_name")
        ],
        scope_columns=_scope_columns_for_table(table),
        relationship_tables=relationship_tables,
        context_sections=context_sections,
    )


def build_schema_bundle_for_tables(qualified_table_names: list[str]) -> SchemaBundle:
    """Build a deterministic schema bundle for an explicit list of tables."""
    cache = _load_snapshot_table_cache()
    if not cache:
        return SchemaBundle(context="", tables=[], source_tables=[])

    exact_lookup = {name.lower(): name for name in cache}
    bare_lookup: dict[str, str] = {}
    for qualified_name in cache:
        bare_lookup.setdefault(qualified_name.split(".")[-1].lower(), qualified_name)

    resolved_tables: list[str] = []
    for raw_name in qualified_table_names:
        normalized = str(raw_name or "").strip().lower()
        if not normalized:
            continue
        resolved_name = exact_lookup.get(normalized) or bare_lookup.get(normalized)
        if resolved_name and resolved_name not in resolved_tables:
            resolved_tables.append(resolved_name)

    tables: list[SchemaTableBundle] = []
    context_parts: list[str] = []
    seen_chunks: set[str] = set()
    for qualified_name in resolved_tables:
        table = cache.get(qualified_name)
        if not table:
            continue
        bundle = _build_table_bundle(table)
        tables.append(bundle)
        for chunk in bundle.context_sections:
            normalized_chunk = chunk.strip()
            if normalized_chunk and normalized_chunk not in seen_chunks:
                seen_chunks.add(normalized_chunk)
                context_parts.append(normalized_chunk)

    return SchemaBundle(
        context="\n\n---\n\n".join(context_parts),
        tables=tables,
        source_tables=[table.qualified_table_name for table in tables],
    )


def _build_bundle_from_snapshot_tables(results: List[Any], query: str) -> SchemaBundle:
    cache = _load_snapshot_table_cache()
    if not cache:
        return SchemaBundle(context="", tables=[], source_tables=[])

    existing_content: set[str] = set()
    existing_chunk_types_by_table: dict[str, set[str]] = {}
    tables: list[SchemaTableBundle] = []
    candidate_tables = _select_bundle_tables(results, cache, query)

    for hit in results:
        payload = _get_hit_payload(hit)
        content = payload.get("content")
        if content:
            existing_content.add(str(content).strip())

        qualified_table_name = payload.get("qualified_table_name")
        if qualified_table_name:
            qualified_table_name = str(qualified_table_name)
            existing_chunk_types_by_table.setdefault(qualified_table_name, set()).add(
                str(payload.get("chunk_type") or payload.get("type") or "unknown")
            )

    context_parts: list[str] = []
    for qualified_table_name in candidate_tables:
        table = cache.get(qualified_table_name)
        if not table:
            continue

        bundle = _build_table_bundle(table)
        tables.append(bundle)
        existing_chunk_types = existing_chunk_types_by_table.get(qualified_table_name, set())
        desired_chunks: list[str] = []

        if "table_summary" not in existing_chunk_types:
            desired_chunks.append(_build_snapshot_table_summary(table))
        if "column_catalog" not in existing_chunk_types:
            desired_chunks.extend(_build_snapshot_column_catalogs(table))
        if "relationship" not in existing_chunk_types:
            desired_chunks.extend(_build_snapshot_relationships(table))

        for chunk in desired_chunks:
            chunk = chunk.strip()
            if chunk and chunk not in existing_content:
                existing_content.add(chunk)
                context_parts.append(chunk)

        if not desired_chunks:
            for chunk in bundle.context_sections:
                normalized_chunk = chunk.strip()
                if normalized_chunk and normalized_chunk not in existing_content:
                    existing_content.add(normalized_chunk)
                    context_parts.append(normalized_chunk)

    if context_parts:
        logger.info(
            "Schema RAG: Built deterministic schema bundle with %d tables and %d supplemental chunks",
            len(tables),
            len(context_parts),
        )
    return SchemaBundle(
        context="\n\n---\n\n".join(context_parts),
        tables=tables,
        source_tables=[table.qualified_table_name for table in tables],
    )


def _build_context_from_results(results: List[Any], query: str) -> str:
    """Backward-compatible string context wrapper over deterministic schema bundles."""
    return _build_schema_bundle_from_results(results, query).context


def _build_schema_bundle_from_results(results: List[Any], query: str) -> SchemaBundle:
    """Extract and deduplicate schema content into a deterministic table bundle."""
    parts = []
    seen: set[str] = set()
    for idx, hit in enumerate(results):
        payload = _get_hit_payload(hit)
        content = payload.get("content")
        score = getattr(hit, "score", 0.0)
        chunk_type = payload.get("chunk_type") or payload.get("type", "unknown")

        logger.info(
            "Schema RAG: Hit %d - score=%.4f, type=%s, content_len=%d",
            idx + 1, score, chunk_type, len(content) if content else 0,
        )

        if content and content.strip() and content not in seen:
            seen.add(content)
            parts.append(content.strip())

    snapshot_bundle = _build_bundle_from_snapshot_tables(results, query)
    if snapshot_bundle.context:
        for chunk in snapshot_bundle.context.split("\n\n---\n\n"):
            normalized_chunk = chunk.strip()
            if normalized_chunk and normalized_chunk not in seen:
                seen.add(normalized_chunk)
                parts.append(normalized_chunk)

    if not parts:
        raise SchemaRAGError("All retrieved chunks were empty or duplicates")

    context = "\n\n---\n\n".join(parts)
    logger.info("Schema RAG: Successfully retrieved %d unique chunks (%d chars total)", len(parts), len(context))
    return SchemaBundle(
        context=(
            "Relevant schema context (retrieved by semantic similarity to your question):\n\n"
            + context
            + "\n\nUse ONLY the tables, columns, and relationships described above. Do NOT infer missing table or column names."
        ),
        tables=snapshot_bundle.tables,
        source_tables=snapshot_bundle.source_tables,
    )


async def _retrieve_qdrant_results(
    query: str,
    settings: Settings,
    qdrant: QdrantClient,
    top_k: int,
) -> list[Any]:
    """Retrieve raw schema hits from Qdrant schema-embeddingV2 collection."""
    logger.info("Schema RAG: Using Qdrant (collection=%s)", SQL_AGENT_COLLECTION)

    try:
        logger.info("Schema RAG: Checking if collection '%s' exists in Qdrant", SQL_AGENT_COLLECTION)
        collections = qdrant.get_collections().collections
        collection_names = [c.name for c in collections]
        logger.info("Schema RAG: Available collections: %s", collection_names)

        if not any(c.name == SQL_AGENT_COLLECTION for c in collections):
            raise SchemaRAGError(
                f"Collection '{SQL_AGENT_COLLECTION}' not found in Qdrant. "
                f"Run 'python scripts/load_live_postgres_schema_embeddings_v2.py' to populate it."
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
            f"Run 'python scripts/load_live_postgres_schema_embeddings_v2.py' to populate it."
        )

    return list(results)


async def _retrieve_pinecone_results(
    query: str,
    settings: Settings,
    top_k: int,
) -> list[Any]:
    """Retrieve raw schema hits from Pinecone index, namespace 'sql' only."""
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
    return results


async def retrieve_schema_context(
    query: str,
    settings: Settings,
    qdrant: QdrantClient,
    top_k: int = DEFAULT_TOP_K,
) -> str:
    """
    Retrieve relevant schema context for a user query.

    - When ISQDRANTDB is True: uses Qdrant schema-embeddingV2 collection.
    - When ISQDRANTDB is False: uses Pinecone index, namespace "sql" only.

    Raises SchemaRAGError on missing collection/index, embedding failure, or no results.
    """
    logger.info("Schema RAG: Starting retrieval for query: %s (top_k=%d)", query[:100], top_k)

    if getattr(settings, "ISQDRANTDB", True):
        logger.info("Schema RAG: Vector DB = Qdrant")
        results = await _retrieve_qdrant_results(query, settings, qdrant, top_k)
        return _build_context_from_results(results, query)

    logger.info("Schema RAG: Vector DB = Pinecone (namespace=%s only)", PINECONE_SQL_NAMESPACE)
    results = await _retrieve_pinecone_results(query, settings, top_k)
    return _build_context_from_results(results, query)


async def retrieve_schema_bundle(
    query: str,
    settings: Settings,
    qdrant: QdrantClient,
    top_k: int = DEFAULT_TOP_K,
) -> SchemaBundle:
    logger.info("Schema RAG: Starting bundle retrieval for query: %s (top_k=%d)", query[:100], top_k)
    if getattr(settings, "ISQDRANTDB", True):
        logger.info("Schema RAG: Vector DB = Qdrant")
        results = await _retrieve_qdrant_results(query, settings, qdrant, top_k)
    else:
        logger.info("Schema RAG: Vector DB = Pinecone (namespace=%s only)", PINECONE_SQL_NAMESPACE)
        results = await _retrieve_pinecone_results(query, settings, top_k)
    return _build_schema_bundle_from_results(results, query)
