"""Tests for SQL Agent schemas and schema bundle retrieval."""

from types import SimpleNamespace

import pytest

from app.services.schema_rag import _build_schema_bundle_from_results, build_schema_bundle_for_tables


def test_sql_agent_request_response_schema() -> None:
    from app.schemas.sql_agent import SQLAgentRequest, SQLAgentResponse

    req = SQLAgentRequest(message="Show my orders")
    assert req.message == "Show my orders"
    assert req.selected_customer_name is None

    resp = SQLAgentResponse(
        content="You have 3 orders.",
        sql="SELECT COUNT(*) AS total_count FROM public.orders WHERE user_id = 'abc';",
        plan=None,
        metadata={"row_count": 3},
    )
    assert resp.content == "You have 3 orders."
    assert "total_count" in resp.sql
    assert resp.metadata["row_count"] == 3


def test_schema_bundle_uses_snapshot_columns_for_candidate_tables() -> None:
    results = [
        SimpleNamespace(
            payload={
                "content": "Table: public.user_addresses",
                "chunk_type": "table_summary",
                "qualified_table_name": "public.user_addresses",
                "referenced_tables": ["public.users"],
            },
            score=0.91,
        )
    ]

    bundle = _build_schema_bundle_from_results(results, "show my addresses")

    assert bundle.tables
    assert bundle.tables[0].qualified_table_name == "public.user_addresses"
    assert "user_id" in bundle.tables[0].scope_columns
    assert "Column catalog for table public.user_addresses" in bundle.context


def test_build_schema_bundle_for_tables_uses_exact_and_bare_names(monkeypatch) -> None:
    import app.services.schema_rag as schema_rag_module

    fake_cache = {
        "public.user_addresses": {
            "qualified_table_name": "public.user_addresses",
            "schema_name": "public",
            "table_name": "user_addresses",
            "columns": [
                {"column_name": "id", "display_type": "uuid", "is_nullable": False},
                {"column_name": "user_id", "display_type": "uuid", "is_nullable": False},
                {"column_name": "line1", "display_type": "text", "is_nullable": True},
            ],
            "primary_key": ["id"],
            "foreign_keys_out": [],
            "indexes": [],
        }
    }

    monkeypatch.setattr(schema_rag_module, "_snapshot_table_cache", fake_cache)

    bundle = build_schema_bundle_for_tables(["user_addresses", "public.user_addresses"])

    assert bundle.source_tables == ["public.user_addresses"]
    assert bundle.tables[0].column_names == ["id", "user_id", "line1"]
    assert "Column catalog for table public.user_addresses" in bundle.context


@pytest.mark.asyncio
async def test_schema_rag_raises_without_collection() -> None:
    from unittest.mock import MagicMock

    from app.core.config import get_settings
    from app.services.schema_rag import SchemaRAGError, retrieve_schema_context

    settings = get_settings()
    mock_qdrant = MagicMock()
    mock_qdrant.get_collections.return_value.collections = []

    with pytest.raises(SchemaRAGError):
        await retrieve_schema_context("how many orders", settings, mock_qdrant)
