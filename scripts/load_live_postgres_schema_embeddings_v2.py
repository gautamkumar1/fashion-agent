#!/usr/bin/env python3
"""
Production-grade live Postgres schema embedding loader.

This script introspects the actual Postgres database metadata, builds rich schema
chunks for tables/columns/relationships/indexes, embeds them, and stores them in
Qdrant collection "schema-embeddingV2".

Why this exists:
- Avoid drift between prisma/schema.prisma and the real database
- Use the real table/column names seen by SQL execution
- Produce stable, re-runnable embeddings with strong operational logging

The script is intentionally standalone so it can be run manually without changing
the current runtime SQL agent path.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
os.chdir(PROJECT_ROOT)

import asyncpg
import httpx
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, OptimizersConfigDiff, PointStruct, VectorParams

from app.core.config import get_settings
from app.core.qdrant import create_qdrant_client

COLLECTION_NAME = "schema-embeddingV2"
EMBED_BATCH_SIZE = 16
COLUMN_CHUNK_SIZE = 20
INDEXING_WAIT_SECONDS = 90
SYSTEM_TABLE_PREFIXES = ("pg_",)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ColumnInfo:
    schema_name: str
    table_name: str
    column_name: str
    ordinal_position: int
    data_type: str
    udt_name: str
    is_nullable: bool
    default_value: str | None
    is_identity: bool
    is_generated: bool
    char_max_length: int | None
    numeric_precision: int | None
    numeric_scale: int | None
    comment: str | None

    @property
    def display_type(self) -> str:
        if self.data_type == "USER-DEFINED":
            return self.udt_name
        if self.char_max_length:
            return f"{self.data_type}({self.char_max_length})"
        if self.numeric_precision is not None and self.numeric_scale is not None:
            return f"{self.data_type}({self.numeric_precision},{self.numeric_scale})"
        if self.numeric_precision is not None:
            return f"{self.data_type}({self.numeric_precision})"
        return self.data_type


@dataclass(slots=True)
class ForeignKeyInfo:
    constraint_name: str
    schema_name: str
    table_name: str
    column_names: list[str]
    ref_schema_name: str
    ref_table_name: str
    ref_column_names: list[str]
    update_rule: str | None
    delete_rule: str | None


@dataclass(slots=True)
class IndexInfo:
    schema_name: str
    table_name: str
    index_name: str
    index_definition: str
    is_unique: bool
    is_primary: bool


@dataclass(slots=True)
class TableInfo:
    schema_name: str
    table_name: str
    table_type: str
    table_comment: str | None
    estimated_rows: int | None
    columns: list[ColumnInfo] = field(default_factory=list)
    primary_key: list[str] = field(default_factory=list)
    foreign_keys_out: list[ForeignKeyInfo] = field(default_factory=list)
    foreign_keys_in: list[ForeignKeyInfo] = field(default_factory=list)
    indexes: list[IndexInfo] = field(default_factory=list)

    @property
    def qualified_name(self) -> str:
        return f"{self.schema_name}.{self.table_name}"


class EmbeddingClient:
    """HTTP embedding client matching the existing workspace embedding API."""

    def __init__(self, url: str) -> None:
        self.url = url.rstrip("/")
        self._client = httpx.Client(timeout=120.0)

    def close(self) -> None:
        self._client.close()

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        response = self._client.post(self.url, json={"text": texts})
        response.raise_for_status()
        data = response.json()
        if "embedding" in data:
            embedding = data["embedding"]
            return embedding if isinstance(embedding[0], list) else [embedding]
        if "embeddings" in data:
            return data["embeddings"]
        if "data" in data:
            return [item["embedding"] for item in data["data"]]
        raise ValueError(f"Unknown embedding response keys: {list(data.keys())}")


def _stable_id(*parts: str) -> str:
    raw = "::".join(parts)
    # Qdrant accepts UUIDs or unsigned integers as point IDs.
    # Use UUIDv5 so IDs stay deterministic across reruns.
    return str(uuid.uuid5(uuid.NAMESPACE_URL, raw))


def _safe_json(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [_safe_json(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _safe_json(v) for k, v in value.items()}
    return str(value)


def _as_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _boolish(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().upper() in {"YES", "TRUE", "T", "1"}


def ensure_collection(client: QdrantClient, name: str, dim: int, recreate: bool) -> None:
    collections = {c.name for c in client.get_collections().collections}
    if recreate and name in collections:
        client.delete_collection(name)
        logger.info("Deleted existing Qdrant collection %s", name)
        collections.remove(name)
    if name not in collections:
        client.create_collection(
            collection_name=name,
            vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
            optimizers_config=OptimizersConfigDiff(indexing_threshold=0),
        )
        logger.info("Created Qdrant collection %s (dim=%d)", name, dim)


def wait_for_indexing(client: QdrantClient, collection_name: str, timeout_seconds: int = INDEXING_WAIT_SECONDS) -> None:
    logger.info("Waiting for Qdrant indexing for collection %s", collection_name)
    client.update_collection(
        collection_name=collection_name,
        optimizers_config=OptimizersConfigDiff(indexing_threshold=1),
    )
    for _ in range(timeout_seconds):
        info = client.get_collection(collection_name)
        indexed = getattr(info, "indexed_vectors_count", 0) or 0
        points = getattr(info, "points_count", 0) or 0
        logger.info("Qdrant index progress: %d/%d indexed", indexed, points)
        if points > 0 and indexed >= points:
            logger.info("Qdrant collection %s is ready", collection_name)
            return
        time.sleep(1)
    logger.warning("Qdrant indexing may still be in progress after %ds", timeout_seconds)


async def fetch_tables(conn: asyncpg.Connection, include_views: bool) -> list[TableInfo]:
    table_types = ("BASE TABLE", "VIEW") if include_views else ("BASE TABLE",)
    rows = await conn.fetch(
        """
        SELECT
            t.table_schema,
            t.table_name,
            t.table_type,
            obj_description(cls.oid, 'pg_class') AS table_comment,
            CASE
                WHEN cls.reltuples IS NULL THEN NULL
                WHEN cls.reltuples < 0 THEN NULL
                ELSE ROUND(cls.reltuples)::BIGINT
            END AS estimated_rows
        FROM information_schema.tables AS t
        JOIN pg_class AS cls
          ON cls.relname = t.table_name
        JOIN pg_namespace AS ns
          ON ns.oid = cls.relnamespace
         AND ns.nspname = t.table_schema
        WHERE t.table_schema NOT IN ('pg_catalog', 'information_schema')
          AND t.table_type = ANY($1::text[])
          AND cls.relkind IN ('r', 'p', 'v', 'm')
        ORDER BY t.table_schema, t.table_name
        """,
        list(table_types),
    )
    tables = []
    for row in rows:
        table_name = str(row["table_name"])
        if table_name.startswith(SYSTEM_TABLE_PREFIXES):
            continue
        tables.append(
            TableInfo(
                schema_name=str(row["table_schema"]),
                table_name=table_name,
                table_type=str(row["table_type"]),
                table_comment=row["table_comment"],
                estimated_rows=_as_int(row["estimated_rows"]),
            )
        )
    return tables


async def fetch_columns(conn: asyncpg.Connection) -> list[ColumnInfo]:
    rows = await conn.fetch(
        """
        SELECT
            c.table_schema,
            c.table_name,
            c.column_name,
            c.ordinal_position,
            c.data_type,
            c.udt_name,
            c.is_nullable,
            c.column_default,
            (c.is_identity = 'YES') AS is_identity,
            (c.is_generated <> 'NEVER') AS is_generated,
            c.character_maximum_length,
            c.numeric_precision,
            c.numeric_scale,
            col_description(cls.oid, c.ordinal_position::int) AS column_comment
        FROM information_schema.columns AS c
        JOIN pg_class AS cls
          ON cls.relname = c.table_name
        JOIN pg_namespace AS ns
          ON ns.oid = cls.relnamespace
         AND ns.nspname = c.table_schema
        WHERE c.table_schema NOT IN ('pg_catalog', 'information_schema')
        ORDER BY c.table_schema, c.table_name, c.ordinal_position
        """
    )
    return [
        ColumnInfo(
            schema_name=str(row["table_schema"]),
            table_name=str(row["table_name"]),
            column_name=str(row["column_name"]),
            ordinal_position=int(row["ordinal_position"]),
            data_type=str(row["data_type"]),
            udt_name=str(row["udt_name"]),
            is_nullable=_boolish(row["is_nullable"]),
            default_value=row["column_default"],
            is_identity=_boolish(row["is_identity"]),
            is_generated=_boolish(row["is_generated"]),
            char_max_length=_as_int(row["character_maximum_length"]),
            numeric_precision=_as_int(row["numeric_precision"]),
            numeric_scale=_as_int(row["numeric_scale"]),
            comment=row["column_comment"],
        )
        for row in rows
    ]


async def fetch_primary_keys(conn: asyncpg.Connection) -> dict[tuple[str, str], list[str]]:
    rows = await conn.fetch(
        """
        SELECT
            ns.nspname AS table_schema,
            cls.relname AS table_name,
            array_agg(att.attname ORDER BY keycols.ordinality) AS column_names
        FROM pg_constraint AS con
        JOIN pg_class AS cls
          ON cls.oid = con.conrelid
        JOIN pg_namespace AS ns
          ON ns.oid = cls.relnamespace
        JOIN unnest(con.conkey) WITH ORDINALITY AS keycols(attnum, ordinality)
          ON TRUE
        JOIN pg_attribute AS att
          ON att.attrelid = cls.oid
         AND att.attnum = keycols.attnum
        WHERE con.contype = 'p'
          AND ns.nspname NOT IN ('pg_catalog', 'information_schema')
        GROUP BY ns.nspname, cls.relname
        """
    )
    return {
        (str(row["table_schema"]), str(row["table_name"])): [str(value) for value in row["column_names"]]
        for row in rows
    }


async def fetch_foreign_keys(conn: asyncpg.Connection) -> list[ForeignKeyInfo]:
    rows = await conn.fetch(
        """
        SELECT
            src_ns.nspname AS table_schema,
            src.relname AS table_name,
            con.conname AS constraint_name,
            array_agg(src_att.attname ORDER BY ord.ordinality) AS column_names,
            dst_ns.nspname AS ref_table_schema,
            dst.relname AS ref_table_name,
            array_agg(dst_att.attname ORDER BY ord.ordinality) AS ref_column_names,
            rc.update_rule,
            rc.delete_rule
        FROM pg_constraint AS con
        JOIN pg_class AS src
          ON src.oid = con.conrelid
        JOIN pg_namespace AS src_ns
          ON src_ns.oid = src.relnamespace
        JOIN pg_class AS dst
          ON dst.oid = con.confrelid
        JOIN pg_namespace AS dst_ns
          ON dst_ns.oid = dst.relnamespace
        JOIN information_schema.referential_constraints AS rc
          ON rc.constraint_name = con.conname
         AND rc.constraint_schema = src_ns.nspname
        JOIN unnest(con.conkey, con.confkey) WITH ORDINALITY AS ord(src_attnum, dst_attnum, ordinality)
          ON TRUE
        JOIN pg_attribute AS src_att
          ON src_att.attrelid = src.oid
         AND src_att.attnum = ord.src_attnum
        JOIN pg_attribute AS dst_att
          ON dst_att.attrelid = dst.oid
         AND dst_att.attnum = ord.dst_attnum
        WHERE con.contype = 'f'
          AND src_ns.nspname NOT IN ('pg_catalog', 'information_schema')
          AND dst_ns.nspname NOT IN ('pg_catalog', 'information_schema')
        GROUP BY
            src_ns.nspname,
            src.relname,
            con.conname,
            dst_ns.nspname,
            dst.relname,
            rc.update_rule,
            rc.delete_rule
        ORDER BY src_ns.nspname, src.relname, con.conname
        """
    )
    return [
        ForeignKeyInfo(
            constraint_name=str(row["constraint_name"]),
            schema_name=str(row["table_schema"]),
            table_name=str(row["table_name"]),
            column_names=[str(value) for value in row["column_names"]],
            ref_schema_name=str(row["ref_table_schema"]),
            ref_table_name=str(row["ref_table_name"]),
            ref_column_names=[str(value) for value in row["ref_column_names"]],
            update_rule=row["update_rule"],
            delete_rule=row["delete_rule"],
        )
        for row in rows
    ]


async def fetch_indexes(conn: asyncpg.Connection) -> list[IndexInfo]:
    rows = await conn.fetch(
        """
        SELECT
            schemaname AS table_schema,
            tablename AS table_name,
            indexname AS index_name,
            indexdef AS index_definition
        FROM pg_indexes
        WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
        ORDER BY schemaname, tablename, indexname
        """
    )
    indexes = []
    for row in rows:
        index_definition = str(row["index_definition"])
        indexes.append(
            IndexInfo(
                schema_name=str(row["table_schema"]),
                table_name=str(row["table_name"]),
                index_name=str(row["index_name"]),
                index_definition=index_definition,
                is_unique=" UNIQUE INDEX " in f" {index_definition.upper()} ",
                is_primary=" PRIMARY KEY " in f" {index_definition.upper()} ",
            )
        )
    return indexes


async def introspect_schema(database_url: str, include_views: bool) -> list[TableInfo]:
    conn = await asyncpg.connect(database_url)
    try:
        tables = await fetch_tables(conn, include_views=include_views)
        columns = await fetch_columns(conn)
        primary_keys = await fetch_primary_keys(conn)
        foreign_keys = await fetch_foreign_keys(conn)
        indexes = await fetch_indexes(conn)
    finally:
        await conn.close()

    table_map = {(table.schema_name, table.table_name): table for table in tables}
    for column in columns:
        table = table_map.get((column.schema_name, column.table_name))
        if table:
            table.columns.append(column)
    for key, columns_list in primary_keys.items():
        table = table_map.get(key)
        if table:
            table.primary_key = columns_list
    for foreign_key in foreign_keys:
        source = table_map.get((foreign_key.schema_name, foreign_key.table_name))
        if source:
            source.foreign_keys_out.append(foreign_key)
        target = table_map.get((foreign_key.ref_schema_name, foreign_key.ref_table_name))
        if target:
            target.foreign_keys_in.append(foreign_key)
    for index in indexes:
        table = table_map.get((index.schema_name, index.table_name))
        if table:
            table.indexes.append(index)

    filtered_tables = [table for table in tables if table.columns]
    filtered_tables.sort(key=lambda item: (item.schema_name, item.table_name))
    return filtered_tables


def _chunk_columns(columns: Sequence[ColumnInfo], size: int = COLUMN_CHUNK_SIZE) -> Iterable[list[ColumnInfo]]:
    for start in range(0, len(columns), size):
        yield list(columns[start : start + size])


def _format_column_line(column: ColumnInfo, primary_key: Sequence[str], foreign_keys: Sequence[ForeignKeyInfo]) -> str:
    flags = []
    if column.column_name in primary_key:
        flags.append("PK")
    fk_targets = []
    for foreign_key in foreign_keys:
        if column.column_name in foreign_key.column_names:
            fk_targets.append(f"{foreign_key.ref_schema_name}.{foreign_key.ref_table_name}")
    if fk_targets:
        flags.append("FK->" + ",".join(sorted(set(fk_targets))))
    if not column.is_nullable:
        flags.append("NOT NULL")
    if column.is_identity:
        flags.append("IDENTITY")
    if column.is_generated:
        flags.append("GENERATED")
    if column.default_value:
        flags.append(f"default={column.default_value}")
    flag_text = f" [{' | '.join(flags)}]" if flags else ""
    comment_text = f" -- {column.comment}" if column.comment else ""
    return f"- {column.column_name}: {column.display_type}{flag_text}{comment_text}"


def _get_scope_columns(table: TableInfo) -> list[str]:
    """Extract ownership/scope columns from a table."""
    available_columns = {col.column_name for col in table.columns}
    scope_column_names = ("user_id", "customer_id", "purchaser_user_id")
    return [col for col in scope_column_names if col in available_columns]


def _build_table_summary_chunk(table: TableInfo) -> dict[str, Any]:
    referenced_tables = sorted(
        {
            f"{foreign_key.ref_schema_name}.{foreign_key.ref_table_name}"
            for foreign_key in table.foreign_keys_out
        }
    )
    referenced_by_tables = sorted(
        {
            f"{foreign_key.schema_name}.{foreign_key.table_name}"
            for foreign_key in table.foreign_keys_in
        }
    )
    scope_columns = _get_scope_columns(table)
    lines = [
        f"Table: {table.qualified_name}",
        f"Table type: {table.table_type}",
        f"Estimated rows: {table.estimated_rows if table.estimated_rows is not None else 'unknown'}",
        f"Column count: {len(table.columns)}",
        f"Primary key: {', '.join(table.primary_key) if table.primary_key else 'none'}",
        f"Outgoing foreign keys: {len(table.foreign_keys_out)}",
        f"Incoming foreign keys: {len(table.foreign_keys_in)}",
        f"Indexes: {len(table.indexes)}",
    ]
    if table.table_comment:
        lines.append(f"Table comment: {table.table_comment}")
    if scope_columns:
        lines.append(f"Ownership/scope columns (use for filtering by user): {', '.join(scope_columns)}")
    if referenced_tables:
        lines.append("References tables: " + ", ".join(referenced_tables))
    if referenced_by_tables:
        lines.append("Referenced by tables: " + ", ".join(referenced_by_tables))
    
    # Add special hints for specific tables
    if table.table_name == "orders" and table.schema_name == "public":
        lines.append("IMPORTANT: This table does NOT contain order amounts or prices. Financial data is in the order_designs table (amount_paid column), linked via order_designs.order_id = orders.id")
        lines.append("For total/average/max order amounts, JOIN orders with order_designs and aggregate amount_paid")
    
    if table.table_name == "order_designs" and table.schema_name == "public":
        lines.append("IMPORTANT: This table contains order financial data (amount_paid column). Link to orders table via order_id foreign key")
        lines.append("For user-scoped queries on order amounts, JOIN with orders table and filter by orders.user_id or orders.customer_id")
    
    lines.append("Use the exact schema-qualified table and column names shown in metadata and companion chunks.")

    return {
        "id": _stable_id(table.schema_name, table.table_name, "summary"),
        "content": "\n".join(lines),
        "metadata": {
            "chunk_type": "table_summary",
            "schema_name": table.schema_name,
            "table_name": table.table_name,
            "qualified_table_name": table.qualified_name,
            "table_type": table.table_type,
            "column_count": len(table.columns),
            "primary_key": list(table.primary_key),
            "foreign_key_out_count": len(table.foreign_keys_out),
            "foreign_key_in_count": len(table.foreign_keys_in),
            "index_count": len(table.indexes),
            "estimated_rows": table.estimated_rows,
            "referenced_tables": referenced_tables,
            "referenced_by_tables": referenced_by_tables,
        },
    }


def _build_column_chunks(table: TableInfo) -> list[dict[str, Any]]:
    chunks = []
    for batch_index, batch in enumerate(_chunk_columns(table.columns), start=1):
        lines = [
            f"Column catalog for table {table.qualified_name} (chunk {batch_index})",
            f"Columns in this chunk: {len(batch)}",
        ]
        lines.extend(
            _format_column_line(column, table.primary_key, table.foreign_keys_out)
            for column in batch
        )
        chunks.append(
            {
                "id": _stable_id(table.schema_name, table.table_name, "columns", str(batch_index)),
                "content": "\n".join(lines),
                "metadata": {
                    "chunk_type": "column_catalog",
                    "schema_name": table.schema_name,
                    "table_name": table.table_name,
                    "qualified_table_name": table.qualified_name,
                    "batch_index": batch_index,
                    "column_count": len(batch),
                    "column_names": [column.column_name for column in batch],
                    "all_column_count": len(table.columns),
                },
            }
        )
    return chunks


def _build_relationship_chunks(table: TableInfo) -> list[dict[str, Any]]:
    chunks = []
    for foreign_key in table.foreign_keys_out:
        lines = [
            f"Foreign key relationship from {table.qualified_name}",
            f"Constraint: {foreign_key.constraint_name}",
            "Join pattern:",
            (
                f"{table.qualified_name}({', '.join(foreign_key.column_names)}) -> "
                f"{foreign_key.ref_schema_name}.{foreign_key.ref_table_name}"
                f"({', '.join(foreign_key.ref_column_names)})"
            ),
            f"Update rule: {foreign_key.update_rule or 'unknown'}",
            f"Delete rule: {foreign_key.delete_rule or 'unknown'}",
        ]
        chunks.append(
            {
                "id": _stable_id(table.schema_name, table.table_name, "fk", foreign_key.constraint_name),
                "content": "\n".join(lines),
                "metadata": {
                    "chunk_type": "relationship",
                    "schema_name": table.schema_name,
                    "table_name": table.table_name,
                    "qualified_table_name": table.qualified_name,
                    "constraint_name": foreign_key.constraint_name,
                    "column_names": list(foreign_key.column_names),
                    "ref_schema_name": foreign_key.ref_schema_name,
                    "ref_table_name": foreign_key.ref_table_name,
                    "ref_column_names": list(foreign_key.ref_column_names),
                    "update_rule": foreign_key.update_rule,
                    "delete_rule": foreign_key.delete_rule,
                },
            }
        )
    return chunks


def _build_index_chunks(table: TableInfo) -> list[dict[str, Any]]:
    chunks = []
    for index in table.indexes:
        lines = [
            f"Index definition for table {table.qualified_name}",
            f"Index name: {index.index_name}",
            f"Unique: {'yes' if index.is_unique else 'no'}",
            f"Primary: {'yes' if index.is_primary else 'no'}",
            f"Definition: {index.index_definition}",
        ]
        chunks.append(
            {
                "id": _stable_id(table.schema_name, table.table_name, "index", index.index_name),
                "content": "\n".join(lines),
                "metadata": {
                    "chunk_type": "index_definition",
                    "schema_name": table.schema_name,
                    "table_name": table.table_name,
                    "qualified_table_name": table.qualified_name,
                    "index_name": index.index_name,
                    "is_unique": index.is_unique,
                    "is_primary": index.is_primary,
                },
            }
        )
    return chunks


def build_schema_chunks(tables: Sequence[TableInfo]) -> list[dict[str, Any]]:
    chunks = []
    for table in tables:
        chunks.append(_build_table_summary_chunk(table))
        chunks.extend(_build_column_chunks(table))
        chunks.extend(_build_relationship_chunks(table))
        chunks.extend(_build_index_chunks(table))
    return chunks


def log_table_summary(tables: Sequence[TableInfo]) -> None:
    total_columns = 0
    total_relationships = 0
    total_indexes = 0
    for table in tables:
        total_columns += len(table.columns)
        total_relationships += len(table.foreign_keys_out)
        total_indexes += len(table.indexes)
        logger.info(
            "TABLE %s | type=%s | columns=%d | pk=%d | fk_out=%d | fk_in=%d | indexes=%d | est_rows=%s",
            table.qualified_name,
            table.table_type,
            len(table.columns),
            len(table.primary_key),
            len(table.foreign_keys_out),
            len(table.foreign_keys_in),
            len(table.indexes),
            table.estimated_rows if table.estimated_rows is not None else "unknown",
        )
    logger.info(
        "INTROSPECTION SUMMARY | tables=%d | columns=%d | outgoing_fks=%d | indexes=%d",
        len(tables),
        total_columns,
        total_relationships,
        total_indexes,
    )


def maybe_write_snapshot(snapshot_path: str | None, tables: Sequence[TableInfo], chunks: Sequence[dict[str, Any]]) -> None:
    if not snapshot_path:
        return
    payload = {
        "generated_at_epoch": int(time.time()),
        "table_count": len(tables),
        "chunk_count": len(chunks),
        "tables": [
            {
                "schema_name": table.schema_name,
                "table_name": table.table_name,
                "qualified_table_name": table.qualified_name,
                "table_type": table.table_type,
                "table_comment": table.table_comment,
                "estimated_rows": table.estimated_rows,
                "primary_key": list(table.primary_key),
                "columns": [
                    {
                        "column_name": column.column_name,
                        "ordinal_position": column.ordinal_position,
                        "display_type": column.display_type,
                        "is_nullable": column.is_nullable,
                        "default_value": column.default_value,
                        "is_identity": column.is_identity,
                        "is_generated": column.is_generated,
                        "comment": column.comment,
                    }
                    for column in table.columns
                ],
                "foreign_keys_out": [
                    {
                        "constraint_name": foreign_key.constraint_name,
                        "column_names": list(foreign_key.column_names),
                        "ref_schema_name": foreign_key.ref_schema_name,
                        "ref_table_name": foreign_key.ref_table_name,
                        "ref_column_names": list(foreign_key.ref_column_names),
                        "update_rule": foreign_key.update_rule,
                        "delete_rule": foreign_key.delete_rule,
                    }
                    for foreign_key in table.foreign_keys_out
                ],
                "indexes": [
                    {
                        "index_name": index.index_name,
                        "index_definition": index.index_definition,
                        "is_unique": index.is_unique,
                        "is_primary": index.is_primary,
                    }
                    for index in table.indexes
                ],
            }
            for table in tables
        ],
        "chunks": [{"id": item["id"], "metadata": item["metadata"]} for item in chunks],
    }
    path = Path(snapshot_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_safe_json(payload), indent=2))
    logger.info("Wrote schema snapshot to %s", path)


def embed_chunks(embedder: EmbeddingClient, chunks: Sequence[dict[str, Any]], batch_size: int) -> list[list[float]]:
    texts = [str(chunk["content"]) for chunk in chunks]
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        vectors.extend(embedder.embed_batch(batch))
        logger.info(
            "EMBEDDING PROGRESS | batch=%d-%d/%d",
            start + 1,
            min(start + len(batch), len(texts)),
            len(texts),
        )
    return vectors


def upsert_chunks(client: QdrantClient, collection_name: str, chunks: Sequence[dict[str, Any]], vectors: Sequence[list[float]]) -> None:
    if len(chunks) != len(vectors):
        raise ValueError(f"Vector count {len(vectors)} does not match chunk count {len(chunks)}")
    points = [
        PointStruct(
            id=chunk["id"],
            vector=vector,
            payload={"content": chunk["content"], **_safe_json(chunk["metadata"])},
        )
        for chunk, vector in zip(chunks, vectors)
    ]
    client.upsert(collection_name=collection_name, points=points)
    logger.info("UPSERT COMPLETE | collection=%s | points=%d", collection_name, len(points))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Introspect live Postgres schema and load embeddings into Qdrant collection schema-embeddingV2."
    )
    parser.add_argument("--recreate", action="store_true", help="Drop and recreate the Qdrant collection before loading.")
    parser.add_argument("--include-views", action="store_true", help="Include SQL views in addition to base tables.")
    parser.add_argument(
        "--snapshot-out",
        type=str,
        default="artifacts/schema_embedding_v2_snapshot.json",
        help="Optional JSON snapshot path for the introspected schema and chunk metadata.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=EMBED_BATCH_SIZE,
        help="Embedding batch size. Default: %(default)s",
    )
    return parser.parse_args()


async def run() -> None:
    args = parse_args()
    settings = get_settings()

    if not settings.DATABASE_URL:
        raise ValueError("DATABASE_URL is required")
    if not settings.EMBEDDING_URL:
        raise ValueError("EMBEDDING_URL is required")
    if not settings.EMBEDDING_DIMENSION:
        raise ValueError("EMBEDDING_DIMENSION is required")

    logger.info("Starting live Postgres schema embedding load")
    logger.info("Target Qdrant collection: %s", COLLECTION_NAME)
    logger.info("Include views: %s", args.include_views)
    logger.info("Embedding API: %s", settings.EMBEDDING_URL)

    introspection_start = time.perf_counter()
    tables = await introspect_schema(settings.DATABASE_URL, include_views=args.include_views)
    introspection_elapsed = time.perf_counter() - introspection_start
    if not tables:
        raise RuntimeError("No user tables were discovered from Postgres introspection")

    log_table_summary(tables)
    logger.info("Introspection completed in %.2fs", introspection_elapsed)

    chunks = build_schema_chunks(tables)
    logger.info("CHUNK SUMMARY | total_chunks=%d", len(chunks))
    maybe_write_snapshot(args.snapshot_out, tables, chunks)

    qdrant_client = create_qdrant_client()
    ensure_collection(qdrant_client, COLLECTION_NAME, settings.EMBEDDING_DIMENSION, args.recreate)

    embedder = EmbeddingClient(settings.EMBEDDING_URL)
    try:
        embed_start = time.perf_counter()
        vectors = embed_chunks(embedder, chunks, batch_size=max(1, int(args.batch_size)))
        logger.info("Embedding completed in %.2fs", time.perf_counter() - embed_start)
    finally:
        embedder.close()

    upsert_start = time.perf_counter()
    upsert_chunks(qdrant_client, COLLECTION_NAME, chunks, vectors)
    logger.info("Upsert completed in %.2fs", time.perf_counter() - upsert_start)

    wait_for_indexing(qdrant_client, COLLECTION_NAME)
    logger.info(
        "DONE | collection=%s | tables=%d | chunks=%d",
        COLLECTION_NAME,
        len(tables),
        len(chunks),
    )


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        logger.warning("Interrupted by user")
