import pytest

from app.services.schema_rag import SchemaBundle, SchemaTableBundle
from app.services.sql_agent import (
    SqlGenerationError,
    SqlValidationError,
    _extract_sql_from_response,
    _format_rows_without_llm,
    _validate_sql_query,
    run_sql_agent,
)


SCHEMA_BUNDLE = SchemaBundle(
    context="""Relevant schema context (retrieved by semantic similarity to your question):

Table: public.user_addresses

---

Column catalog for table public.user_addresses (chunk 1)
Columns in this chunk: 6
- id: uuid [PK]
- user_id: uuid [FK->public.users]
- address_type: text
- label: text
- line1: text
- created_at: timestamp

Use ONLY the tables, columns, and relationships described above. Do NOT infer missing table or column names.""",
    tables=[
        SchemaTableBundle(
            qualified_table_name="public.user_addresses",
            schema_name="public",
            table_name="user_addresses",
            column_names=["id", "user_id", "address_type", "label", "line1", "created_at"],
            scope_columns=["user_id"],
            relationship_tables=["public.users"],
            context_sections=[],
        )
    ],
    source_tables=["public.user_addresses"],
)


def test_extract_sql_from_response_accepts_wrapped_sql() -> None:
    sql = _extract_sql_from_response("<sql>SELECT COUNT(*) AS total_count FROM public.user_addresses WHERE user_id = 'user-123';</sql>")

    assert sql == "SELECT COUNT(*) AS total_count FROM public.user_addresses WHERE user_id = 'user-123';"


def test_extract_sql_from_response_rejects_plain_text() -> None:
    with pytest.raises(SqlGenerationError):
        _extract_sql_from_response("SELECT * FROM public.user_addresses;")


def test_validate_sql_query_accepts_scoped_select() -> None:
    sql = _validate_sql_query(
        "SELECT COUNT(*) AS total_count FROM public.user_addresses WHERE user_id = 'user-123';",
        SCHEMA_BUNDLE,
        "user-123",
    )

    assert "FROM public.user_addresses" in sql
    assert "WHERE user_id = 'user-123'" in sql


def test_validate_sql_query_rejects_missing_scope() -> None:
    with pytest.raises(SqlValidationError):
        _validate_sql_query(
            "SELECT COUNT(*) AS total_count FROM public.user_addresses;",
            SCHEMA_BUNDLE,
            "user-123",
        )


def test_format_rows_without_llm_handles_scalar_totals() -> None:
    content = _format_rows_without_llm([{"total_amount": 149.50}])

    assert content == "The total amount is 149.5."


@pytest.mark.asyncio
async def test_run_sql_agent_repairs_after_execution_error(monkeypatch) -> None:
    class _Settings:
        LLAMA_URL = "http://example.local/chat"
        DATABASE_URL = "postgresql://unused"

    generation_counter = {"count": 0}
    execution_counter = {"count": 0}

    async def fake_retrieve_schema_bundle(**kwargs):
        return SCHEMA_BUNDLE

    async def fake_chat(messages, url, temperature=0.0, seed=42, timeout=None, max_tokens=None, stop=None):
        del url, temperature, seed, timeout, max_tokens, stop
        generation_counter["count"] += 1
        system_prompt = messages[0]["content"]
        if "friendly customer service assistant" in system_prompt:
            return "You have 2 saved addresses."
        if "PostgreSQL SQL query checker" in system_prompt:
            if "COUNT(*) AS total_count" in system_prompt:
                return "<sql>SELECT COUNT(*) AS total_count FROM public.user_addresses WHERE user_id = 'user-123';</sql>"
            return "<sql>SELECT id, user_id FROM public.user_addresses WHERE user_id = 'user-123';</sql>"
        if "PostgreSQL execution error" in system_prompt:
            return "<sql>SELECT COUNT(*) AS total_count FROM public.user_addresses WHERE user_id = 'user-123';</sql>"
        return "<sql>SELECT id, user_id FROM public.user_addresses WHERE user_id = 'user-123';</sql>"

    async def fake_execute_sql(database_url, sql, customer_id, chatbot_user_id):
        del database_url, customer_id, chatbot_user_id
        execution_counter["count"] += 1
        if execution_counter["count"] == 1:
            raise Exception('column "id" does not exist in execution context')
        assert "COUNT(*) AS total_count" in sql
        return [{"total_count": 2}]

    monkeypatch.setattr("app.services.sql_agent.retrieve_schema_bundle", fake_retrieve_schema_bundle)
    monkeypatch.setattr("app.services.sql_agent.chat", fake_chat)
    monkeypatch.setattr("app.services.sql_agent._execute_sql", fake_execute_sql)

    result = await run_sql_agent(
        message="How many addresses do I have?",
        settings=_Settings(),
        qdrant=None,
        customer_id="user-123",
        user_id=42,
    )

    assert result["content"] == "You have 2 saved addresses."
    assert result["sql"] == "SELECT COUNT(*) AS total_count FROM public.user_addresses WHERE user_id = 'user-123' LIMIT 50;"
    assert result["metadata"]["repair_count"] == 1
    assert generation_counter["count"] >= 3


@pytest.mark.asyncio
async def test_run_sql_agent_checker_fixes_query_before_validation(monkeypatch) -> None:
    class _Settings:
        LLAMA_URL = "http://example.local/chat"
        DATABASE_URL = "postgresql://unused"

    async def fake_retrieve_schema_bundle(**kwargs):
        return SCHEMA_BUNDLE

    async def fake_chat(messages, url, temperature=0.0, seed=42, timeout=None, max_tokens=None, stop=None):
        del url, temperature, seed, timeout, max_tokens, stop
        system_prompt = messages[0]["content"]
        if "friendly customer service assistant" in system_prompt:
            return "You have 2 saved addresses."
        if "PostgreSQL SQL query checker" in system_prompt:
            return "<sql>SELECT COUNT(*) AS total_count FROM public.user_addresses WHERE user_id = 'user-123';</sql>"
        return "<sql>SELECT bogus FROM public.user_addresses WHERE user_id = 'user-123';</sql>"

    async def fake_execute_sql(database_url, sql, customer_id, chatbot_user_id):
        del database_url, customer_id, chatbot_user_id
        assert sql == "SELECT COUNT(*) AS total_count FROM public.user_addresses WHERE user_id = 'user-123' LIMIT 50;"
        return [{"total_count": 2}]

    monkeypatch.setattr("app.services.sql_agent.retrieve_schema_bundle", fake_retrieve_schema_bundle)
    monkeypatch.setattr("app.services.sql_agent.chat", fake_chat)
    monkeypatch.setattr("app.services.sql_agent._execute_sql", fake_execute_sql)

    result = await run_sql_agent(
        message="How many addresses do I have?",
        settings=_Settings(),
        qdrant=None,
        customer_id="user-123",
        user_id=42,
    )

    assert result["content"] == "You have 2 saved addresses."
    assert result["sql"] == "SELECT COUNT(*) AS total_count FROM public.user_addresses WHERE user_id = 'user-123' LIMIT 50;"
    assert result["metadata"]["repair_count"] == 0
