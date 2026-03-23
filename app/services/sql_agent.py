"""Pure text-to-SQL agent with schema bundles and repair retries."""

from __future__ import annotations

import asyncio
import decimal
import json
import logging
import re
import time as time_module
import uuid
from datetime import date, datetime, time
from typing import Any, Optional

import asyncpg
import sqlglot
from qdrant_client import QdrantClient
from sqlglot import exp

from app.core.config import Settings
from app.core.llm import chat
from app.services.schema_rag import (
    SQL_AGENT_COLLECTION,
    SchemaBundle,
    SchemaRAGError,
    SchemaTableBundle,
    build_schema_bundle_for_tables,
    retrieve_schema_bundle,
)

logger = logging.getLogger(__name__)

_db_pool: Optional[asyncpg.Pool] = None
_db_pool_lock = asyncio.Lock()

SQL_AGENT_SCHEMA_TOP_K = 12
SQL_AGENT_SCHEMA_CHAR_BUDGET = 2000
SQL_AGENT_TABLE_SELECTION_TIMEOUT_SECONDS = 12.0
SQL_AGENT_TABLE_SELECTION_MAX_TOKENS = 160
SQL_AGENT_GENERATION_TIMEOUT_SECONDS = 60.0
SQL_AGENT_REPAIR_TIMEOUT_SECONDS = 70.0
SQL_AGENT_GENERATION_MAX_TOKENS = 80
SQL_AGENT_CHECK_TIMEOUT_SECONDS = 25.0
SQL_AGENT_CHECK_MAX_TOKENS = 128
SQL_AGENT_REPAIR_MAX_TOKENS = 160
SQL_AGENT_FORMAT_TIMEOUT_SECONDS = 15.0
SQL_AGENT_FORMAT_MAX_TOKENS = 96
SQL_AGENT_RESULT_LIMIT = 50
SQL_AGENT_MAX_REPAIR_ATTEMPTS = 2
SQL_AGENT_SELECTED_TABLE_LIMIT = 4
SQL_CANNOT_ANSWER_TOKEN = "CANNOT_ANSWER"
SQL_SCOPE_COLUMNS = ("user_id", "customer_id", "purchaser_user_id")
SQL_FORBIDDEN_KEYWORDS = ("INSERT", "UPDATE", "DELETE", "DROP", "CREATE", "ALTER", "TRUNCATE", "GRANT", "REVOKE")
SQL_WRAPPER_RE = re.compile(r"^\s*<sql>\s*(.*?)\s*</sql>\s*$", re.IGNORECASE | re.DOTALL)

SQL_GENERATION_PROMPT = """You are a PostgreSQL text-to-SQL assistant for a customer-facing chatbot.

Return exactly one of these two outputs:
1. <sql>SELECT ...;</sql>
2. CANNOT_ANSWER

User ID for filtering: '{scope_value}'
Maximum result limit: {max_limit}

Schema bundle:
{schema_context}

Rules:
- Generate exactly one PostgreSQL SELECT statement.
- Use only tables, columns, and joins shown in the schema bundle.
- Table names use format: schema.table_name (e.g., public.orders, public.support_ticket)
- CRITICAL: Always include a WHERE clause that filters by the user's ownership column.
- SCOPE COLUMN SELECTION: The schema bundle shows "Ownership/scope columns for WHERE clause" with data types.
  * If the user ID contains dashes (UUID format like '{scope_value}'), use the text/UUID column (customer_id or purchaser_user_id).
  * If the user ID is a plain number, use user_id.
  * The schema bundle indicates which columns accept UUID values - look for "Use these columns for UUID user filtering".
- Example correct format: SELECT * FROM public.support_ticket WHERE customer_id = '{scope_value}';
- WRONG: Do NOT put the user ID in the table path like public."{scope_value}".table
- WRONG: Do NOT use user_id (integer) for UUID values - it will cause a type error!
- The 'id' column is the primary key - do NOT filter by 'id', filter by the appropriate scope column.
- For count queries, alias the aggregate as total_count.
- For total/sum queries, alias the aggregate as total_amount.
- For list/detail queries, include ORDER BY when possible and never exceed LIMIT {max_limit}.
- Do not output markdown, explanations, comments, placeholders, or multiple statements.
- If the schema bundle is not sufficient to answer safely, return CANNOT_ANSWER.

Special Cases - Order Financial Data:
- IMPORTANT: The orders table does NOT contain amount/price columns. Financial data is in the order_designs table.
- order_designs table has column 'amount_paid' (numeric) and is linked via order_designs.order_id = orders.id
- For queries about order amounts, totals, or financial data, you MUST JOIN orders with order_designs:
  * Total order amount: SELECT SUM(od.amount_paid) AS total_amount FROM public.orders o JOIN public.order_designs od ON o.id = od.order_id WHERE o.user_id = '{scope_value}';
  * Average order amount: SELECT AVG(od.amount_paid) AS average_amount FROM public.orders o JOIN public.order_designs od ON o.id = od.order_id WHERE o.user_id = '{scope_value}';
  * Largest order by amount: SELECT o.*, od.amount_paid FROM public.orders o JOIN public.order_designs od ON o.id = od.order_id WHERE o.user_id = '{scope_value}' ORDER BY od.amount_paid DESC LIMIT 1;
  * Orders with amount filter: SELECT o.*, od.amount_paid FROM public.orders o JOIN public.order_designs od ON o.id = od.order_id WHERE o.user_id = '{scope_value}' AND od.amount_paid > 100 ORDER BY o.order_date DESC;
- Always apply the user scope filter on the orders table (o.user_id or o.customer_id), not on order_designs.

{repair_instructions}
User question: {question}
"""

TABLE_SELECTION_PROMPT = """You are selecting the minimum set of PostgreSQL tables needed to answer a user question.

Return JSON only with this exact shape:
{{"tables":["schema.table"],"reason":"short reason"}}

User question: {question}

Candidate tables:
{table_options}

Rules:
- Choose at most {max_tables} tables.
- Use only tables from the candidate list.
- Prefer the smallest set of tables that can answer the question.
- If a join is obviously required, include the joined table too.
- Do not include explanations outside the JSON object.
"""

SQL_CHECK_PROMPT = """You are a PostgreSQL SQL query checker.

Return exactly one of these two outputs:
1. <sql>SELECT ...;</sql>
2. CANNOT_ANSWER

User question: {question}
User ID for filtering: '{scope_value}'
Maximum result limit: {max_limit}

Schema bundle:
{schema_context}

Candidate SQL:
{candidate_sql}

Rules:
- Correct common SQL mistakes before execution.
- Use only tables, columns, and joins shown in the schema bundle.
- Table names use format: schema.table_name (e.g., public.orders, public.support_ticket)
- CRITICAL SCOPE COLUMN SELECTION: The schema bundle shows "Ownership/scope columns for WHERE clause" with data types.
  * If the user ID contains dashes (UUID format like '{scope_value}'), use the text/UUID column (customer_id or purchaser_user_id).
  * If the user ID is a plain number, use user_id.
  * Check the schema bundle for "Use these columns for UUID user filtering" to identify the correct column.
- CRITICAL TYPE CHECKING: If you see "user_id = '<uuid-with-dashes>'", that's WRONG! user_id is integer type.
  * Replace it with customer_id or purchaser_user_id (whichever the table has) for UUID values.
- Example correct format: SELECT * FROM public.support_ticket WHERE customer_id = '{scope_value}';
- WRONG: Do NOT put the user ID in the table path like public."{scope_value}".table
- WRONG: Do NOT use user_id (integer column) with UUID string values!
- The 'id' column is the primary key - do NOT filter by 'id', filter by the appropriate scope column.
- Keep the query as a single PostgreSQL SELECT statement.
- Never output explanations, markdown, comments, or multiple statements.
- If the SQL already looks correct, return it unchanged in the required wrapper.
- If the query cannot be made safe from the provided schema, return CANNOT_ANSWER.
"""

RESULT_FORMATTING_PROMPT = """You are a friendly customer service assistant.

The user asked: "{question}"

Database results (JSON):
{results}

Write a natural, helpful response (1-3 sentences). Be concise and friendly.
If no results: "I couldn't find any matching records."
Round numbers nicely. Don't mention SQL or technical terms."""


class SqlGenerationError(Exception):
    """Raised when the model cannot produce usable SQL."""

    def __init__(self, message: str, candidate_sql: Optional[str] = None) -> None:
        super().__init__(message)
        self.candidate_sql = candidate_sql


class SqlValidationError(Exception):
    """Raised when generated SQL violates local rules."""

    def __init__(self, message: str, candidate_sql: Optional[str] = None) -> None:
        super().__init__(message)
        self.candidate_sql = candidate_sql


def _json_default(obj: Any) -> Any:
    if isinstance(obj, decimal.Decimal):
        return float(obj)
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(obj, uuid.UUID):
        return str(obj)
    if isinstance(obj, bytes):
        return obj.hex()
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _serialize_rows(rows: list[dict[str, Any]]) -> str:
    return json.dumps(rows, default=_json_default, indent=2)


async def _get_db_pool(database_url: str) -> asyncpg.Pool:
    global _db_pool
    if _db_pool is None:
        async with _db_pool_lock:
            if _db_pool is None:
                _db_pool = await asyncpg.create_pool(
                    dsn=database_url,
                    min_size=1,
                    max_size=10,
                    command_timeout=30,
                    max_inactive_connection_lifetime=300,
                )
    return _db_pool


async def close_db_pool() -> None:
    global _db_pool
    if _db_pool is not None:
        await _db_pool.close()
        _db_pool = None


async def _execute_sql(
    database_url: str,
    sql: str,
    customer_id: str,
    chatbot_user_id: Optional[int],
) -> list[dict[str, Any]]:
    pool = await _get_db_pool(database_url)
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.user_id', $1, true)", str(customer_id))
            await conn.execute(
                "SELECT set_config('app.chatbot_user_id', $1, true)",
                str(chatbot_user_id) if chatbot_user_id is not None else "",
            )
            rows = await conn.fetch(sql)
            return [dict(r) for r in rows]


def _build_messages(system_prompt: str, user_message: str) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_message},
    ]


def _truncate_schema_context(schema_context: str, max_chars: int) -> str:
    if len(schema_context) <= max_chars:
        return schema_context

    parts = schema_context.split("\n\n---\n\n")
    kept: list[str] = []
    current_length = 0
    for part in parts:
        separator_len = 0 if not kept else len("\n\n---\n\n")
        next_length = current_length + separator_len + len(part)
        if next_length > max_chars:
            break
        kept.append(part)
        current_length = next_length

    trimmed = "\n\n---\n\n".join(kept) if kept else schema_context[: max_chars - 64].rstrip()
    return trimmed + "\n\n[Trimmed to the highest-signal schema bundle for latency.]"


def _humanize_identifier(identifier: str) -> str:
    return identifier.replace("_", " ").strip()


def _format_date_value(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if "T" in text:
        return text.split("T", 1)[0]
    if " " in text:
        return text.split(" ", 1)[0]
    return text or None


def _format_rows_without_llm(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "I couldn't find any matching records."

    if len(rows) == 1 and len(rows[0]) == 1:
        key, value = next(iter(rows[0].items()))
        if key == "total_count":
            return f"The total is {value}."
        if key == "total_amount":
            return f"The total amount is {value}."
        return f"{_humanize_identifier(key).capitalize()}: {value}."

    preview_lines = []
    for row in rows[:5]:
        parts = []
        for key, value in row.items():
            if value in (None, "", []):
                continue
            formatted = _format_date_value(value) if "date" in key or key.endswith("_at") else str(value)
            parts.append(f"{_humanize_identifier(key)}: {formatted}")
        if parts:
            preview_lines.append(", ".join(parts[:4]))

    if preview_lines:
        return "Here are the matching records: " + "; ".join(preview_lines) + "."
    return f"Found {len(rows)} result(s)."


def _build_repair_instructions(repair_reason: Optional[str], previous_sql: Optional[str]) -> str:
    if not repair_reason:
        return "This is the first attempt. Think carefully before choosing joins and filters."
    lines = [
        "Repair request:",
        f"- Previous failure: {repair_reason}",
    ]
    if previous_sql:
        lines.append(f"- Previous SQL: {previous_sql}")
    
    # Check for type mismatch errors (UUID string vs integer column)
    if "invalid input syntax for type integer" in (repair_reason or "").lower():
        lines.append("- CRITICAL TYPE ERROR: You used user_id (integer column) with a UUID string value!")
        lines.append("- The schema shows which columns accept UUID values - look for 'Use these columns for UUID user filtering'.")
        lines.append("- For support_ticket table: use customer_id (text), NOT user_id (integer)")
        lines.append("- WRONG: WHERE user_id = '<uuid-with-dashes>'")
        lines.append("- CORRECT: WHERE customer_id = '<uuid-with-dashes>'")
        lines.append("- Check the schema bundle to find the text/UUID column for this table.")
    elif "ownership" in (repair_reason or "").lower() or "scoped" in (repair_reason or "").lower():
        lines.append("- CRITICAL FIX NEEDED: Add WHERE clause with the correct scope column to filter by user.")
        lines.append("- The scope column goes IN the WHERE clause, NOT in the table name path.")
        lines.append("- If the user ID contains dashes (UUID), use customer_id or purchaser_user_id (text type).")
        lines.append("- If the user ID is a plain number, use user_id (integer type).")
        lines.append("- WRONG: FROM public.\"<user_id>\".table_name")
        lines.append("- CORRECT: FROM public.table_name WHERE customer_id = '<uuid>'")
        lines.append("- The 'id' column is the primary key, NOT the user ownership column.")
    lines.append("- Fix the problem and return only corrected SQL in the required wrapper.")
    return "\n".join(lines)


def _extract_sql_from_response(llm_response: str) -> str:
    text = (llm_response or "").strip()
    if not text:
        raise SqlGenerationError("LLM returned an empty response.")
    if text == SQL_CANNOT_ANSWER_TOKEN:
        raise SqlGenerationError("Model could not answer safely.")

    match = SQL_WRAPPER_RE.match(text)
    if not match:
        raise SqlGenerationError("LLM response must be wrapped in <sql>...</sql>.")

    sql = match.group(1).strip()
    if not sql:
        raise SqlGenerationError("Wrapped SQL block was empty.")
    return sql


def _extract_json_object(llm_response: str) -> dict[str, Any]:
    text = (llm_response or "").strip()
    if not text:
        raise ValueError("LLM returned an empty JSON response.")
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("LLM did not return a JSON object.")
    return json.loads(text[start : end + 1])


def _format_candidate_table_options(schema_bundle: SchemaBundle) -> str:
    lines: list[str] = []
    for table in schema_bundle.tables:
        relationship_text = ", ".join(table.relationship_tables[:3]) if table.relationship_tables else "none"
        columns_preview = ", ".join(table.column_names[:8]) if table.column_names else "unknown"
        lines.append(
            f"- {table.qualified_table_name} | scope={','.join(table.scope_columns) or 'none'} | "
            f"columns={columns_preview} | joins={relationship_text}"
        )
    return "\n".join(lines)


def _normalize_selected_tables(raw_tables: Any, schema_bundle: SchemaBundle) -> list[str]:
    if not isinstance(raw_tables, list):
        return []

    exact_lookup = {name.lower(): name for name in schema_bundle.source_tables}
    bare_lookup: dict[str, str] = {}
    for name in schema_bundle.source_tables:
        bare_lookup.setdefault(name.split(".")[-1].lower(), name)

    selected: list[str] = []
    for raw_value in raw_tables:
        normalized = str(raw_value or "").strip().lower()
        if not normalized:
            continue
        resolved = exact_lookup.get(normalized) or bare_lookup.get(normalized)
        if resolved and resolved not in selected:
            selected.append(resolved)
    return selected[:SQL_AGENT_SELECTED_TABLE_LIMIT]


async def _select_relevant_tables(message: str, schema_bundle: SchemaBundle, settings: Settings) -> tuple[list[str], Optional[str]]:
    if not schema_bundle.tables:
        return [], None
    if len(schema_bundle.tables) <= SQL_AGENT_SELECTED_TABLE_LIMIT:
        return schema_bundle.source_tables[:SQL_AGENT_SELECTED_TABLE_LIMIT], "Used all retrieved candidate tables."

    prompt = TABLE_SELECTION_PROMPT.format(
        question=message,
        table_options=_format_candidate_table_options(schema_bundle),
        max_tables=SQL_AGENT_SELECTED_TABLE_LIMIT,
    )
    messages = _build_messages(prompt, message)
    response = await chat(
        messages,
        settings.LLAMA_URL,
        temperature=0.0,
        seed=42,
        timeout=SQL_AGENT_TABLE_SELECTION_TIMEOUT_SECONDS,
        max_tokens=SQL_AGENT_TABLE_SELECTION_MAX_TOKENS,
    )
    payload = _extract_json_object(response)
    selected_tables = _normalize_selected_tables(payload.get("tables"), schema_bundle)
    if not selected_tables:
        raise ValueError("No valid table selection returned by LLM.")
    reason = str(payload.get("reason") or "").strip() or None
    return selected_tables, reason


def _resolve_schema_table(table_expr: exp.Table, schema_bundle: SchemaBundle) -> Optional[SchemaTableBundle]:
    table_name = (table_expr.name or "").lower()
    schema_name = (table_expr.db or "").lower()
    qualified_name = f"{schema_name}.{table_name}" if schema_name else table_name
    for table in schema_bundle.tables:
        if table.qualified_table_name.lower() == qualified_name or table.table_name.lower() == table_name:
            return table
    return None


def _table_alias_map(stmt: exp.Expression, schema_bundle: SchemaBundle) -> dict[str, SchemaTableBundle]:
    aliases: dict[str, SchemaTableBundle] = {}
    for table_expr in stmt.find_all(exp.Table):
        table_bundle = _resolve_schema_table(table_expr, schema_bundle)
        if table_bundle is None:
            continue
        aliases[table_expr.name.lower()] = table_bundle
        aliases[table_bundle.table_name.lower()] = table_bundle
        alias_name = (table_expr.alias_or_name or table_expr.name or "").lower()
        if alias_name:
            aliases[alias_name] = table_bundle
        qualified_name = table_bundle.qualified_table_name.lower()
        aliases[qualified_name] = table_bundle
    return aliases


def _extract_literal_value(expr_node: exp.Expression) -> Optional[str]:
    if isinstance(expr_node, exp.Paren):
        return _extract_literal_value(expr_node.this)
    if isinstance(expr_node, (exp.Cast, exp.TryCast)):
        return _extract_literal_value(expr_node.this)
    if isinstance(expr_node, exp.Literal):
        return str(expr_node.this)
    return None


def _enforce_limit_string(sql: str, max_limit: int) -> str:
    sql = sql.strip().rstrip(";")
    match = re.search(r"\s+LIMIT\s+(\d+)(?:\s+OFFSET\s+\d+)?\s*$", sql, re.IGNORECASE)
    if match:
        existing = int(match.group(1))
        if existing <= max_limit:
            return sql + ";"
        limited = re.sub(
            r"(\s+LIMIT\s+)\d+",
            lambda m: m.group(1) + str(max_limit),
            sql,
            count=1,
            flags=re.IGNORECASE,
        )
        return limited + ";"
    return sql + f" LIMIT {max_limit};"


def _auto_fix_scope_column_type_mismatch(sql: str, schema_bundle: SchemaBundle, customer_id: str) -> str:
    """
    Auto-fix common scope column type mismatches.
    
    If the customer_id is a UUID (contains dashes) and the SQL uses user_id,
    replace it with customer_id or purchaser_user_id based on the table's schema.
    """
    logger.info("SQL Agent | Auto-fix: Starting scope column type mismatch check")
    logger.info("SQL Agent | Auto-fix: Input SQL: %s", sql)
    logger.info("SQL Agent | Auto-fix: Customer ID: %s", customer_id)
    
    # Check if customer_id looks like a UUID
    if "-" not in customer_id:
        logger.info("SQL Agent | Auto-fix: customer_id is not a UUID, skipping")
        return sql  # Not a UUID, no fix needed
    
    # Build a map of tables to their UUID-compatible scope columns
    uuid_scope_columns_by_table: dict[str, str] = {}
    logger.info("SQL Agent | Auto-fix: Checking %d tables in schema bundle", len(schema_bundle.tables))
    
    for table in schema_bundle.tables:
        logger.info(
            "SQL Agent | Auto-fix: Checking table %s with scope columns: %s",
            table.table_name,
            table.scope_columns,
        )
        # Find UUID-compatible scope columns (customer_id or purchaser_user_id)
        for scope_col in table.scope_columns:
            if scope_col in ("customer_id", "purchaser_user_id"):
                # Use the table name for matching
                table_key = table.table_name.lower()
                uuid_scope_columns_by_table[table_key] = scope_col
                logger.info(
                    "SQL Agent | Auto-fix: Found UUID column %s for table %s",
                    scope_col,
                    table_key,
                )
                break
    
    logger.info(
        "SQL Agent | Auto-fix: UUID scope columns map: %s",
        uuid_scope_columns_by_table,
    )
    
    if not uuid_scope_columns_by_table:
        logger.info("SQL Agent | Auto-fix: No tables with UUID columns found")
        return sql  # No tables with UUID columns
    
    # Fix user_id = 'uuid...' patterns
    fixed_sql = sql
    for table_name, uuid_column in uuid_scope_columns_by_table.items():
        # Check if this table is used in the SQL
        if table_name in sql.lower():
            logger.info(
                "SQL Agent | Auto-fix: Table %s found in SQL, checking for user_id pattern",
                table_name,
            )
            # Replace user_id with the correct UUID column
            # Pattern: user_id = 'uuid' or user_id='uuid'
            pattern = r'\buser_id\s*=\s*[\'"]' + re.escape(customer_id) + r'[\'"]'
            replacement = f'{uuid_column} = \'{customer_id}\''
            logger.info("SQL Agent | Auto-fix: Using pattern: %s", pattern)
            logger.info("SQL Agent | Auto-fix: Replacement: %s", replacement)
            fixed_sql = re.sub(pattern, replacement, fixed_sql, flags=re.IGNORECASE)
            
            if fixed_sql != sql:
                logger.info(
                    "SQL Agent | Auto-fixed scope column type mismatch: user_id -> %s for table %s",
                    uuid_column,
                    table_name,
                )
    
    logger.info("SQL Agent | Auto-fix: Final SQL: %s", fixed_sql)
    return fixed_sql


def _validate_sql_query(sql: str, schema_bundle: SchemaBundle, customer_id: str) -> str:
    normalized_sql = (sql or "").strip()
    if not normalized_sql:
        raise SqlValidationError("Generated SQL was empty.", candidate_sql=sql)
    if "--" in normalized_sql or "/*" in normalized_sql or "*/" in normalized_sql:
        raise SqlValidationError("SQL comments are not allowed.", candidate_sql=sql)

    try:
        statements = sqlglot.parse(normalized_sql, dialect="postgres")
    except Exception as exc:
        raise SqlValidationError("Generated SQL could not be parsed.", candidate_sql=sql) from exc

    if len(statements) != 1:
        raise SqlValidationError("Exactly one SQL statement is allowed.", candidate_sql=sql)

    stmt = statements[0]
    if not isinstance(stmt, exp.Select):
        raise SqlValidationError("Only SELECT queries are allowed.", candidate_sql=sql)
    if stmt.find(exp.With):
        raise SqlValidationError("CTEs are not allowed in the SQL agent.", candidate_sql=sql)

    sql_upper = normalized_sql.upper()
    for keyword in SQL_FORBIDDEN_KEYWORDS:
        if re.search(rf"\b{re.escape(keyword)}\b", sql_upper):
            raise SqlValidationError(f"Statement type '{keyword}' is not allowed.", candidate_sql=sql)

    alias_map = _table_alias_map(stmt, schema_bundle)
    used_tables: list[SchemaTableBundle] = []
    for table_expr in stmt.find_all(exp.Table):
        table_bundle = _resolve_schema_table(table_expr, schema_bundle)
        if table_bundle is None:
            table_name = f"{table_expr.db}.{table_expr.name}" if table_expr.db else table_expr.name
            raise SqlValidationError(f"Table '{table_name}' is not present in the schema bundle.", candidate_sql=sql)
        if table_bundle not in used_tables:
            used_tables.append(table_bundle)

    if not used_tables:
        raise SqlValidationError("No valid table reference found in SQL.", candidate_sql=sql)

    for column in stmt.find_all(exp.Column):
        if (column.name or "").strip() == "*":
            continue
        column_name = (column.name or "").lower()
        table_ref = (column.table or "").lower()
        if table_ref:
            table_bundle = alias_map.get(table_ref)
            if table_bundle is None:
                raise SqlValidationError(f"Unknown table alias '{table_ref}' in column reference.", candidate_sql=sql)
            if column_name not in {value.lower() for value in table_bundle.column_names}:
                raise SqlValidationError(
                    f"Column '{column_name}' is not available on {table_bundle.qualified_table_name}.",
                    candidate_sql=sql,
                )
            continue
        if not any(column_name in {value.lower() for value in table_bundle.column_names} for table_bundle in used_tables):
            raise SqlValidationError(f"Unknown column '{column_name}'.", candidate_sql=sql)

    where_clause = stmt.find(exp.Where)
    if where_clause is None:
        raise SqlValidationError("Generated SQL is missing a required ownership filter.", candidate_sql=sql)

    scope_filter_found = False
    bundle_scope_columns = {
        table_bundle.qualified_table_name.lower(): {column.lower() for column in table_bundle.scope_columns}
        for table_bundle in used_tables
    }
    used_scope_columns = set().union(*bundle_scope_columns.values()) if bundle_scope_columns else set()

    for eq_node in where_clause.find_all(exp.EQ):
        for left, right in ((eq_node.this, eq_node.expression), (eq_node.expression, eq_node.this)):
            if not isinstance(left, exp.Column):
                continue
            column_name = (left.name or "").lower()
            if column_name not in SQL_SCOPE_COLUMNS:
                continue
            table_ref = (left.table or "").lower()
            if table_ref:
                table_bundle = alias_map.get(table_ref)
                if table_bundle is None:
                    continue
                if column_name not in bundle_scope_columns.get(table_bundle.qualified_table_name.lower(), set()):
                    continue
            elif column_name not in used_scope_columns:
                continue
            literal_value = _extract_literal_value(right)
            if literal_value == customer_id:
                scope_filter_found = True
                break
        if scope_filter_found:
            break

    if not scope_filter_found:
        raise SqlValidationError(
            "Generated SQL is missing the required scoped equality filter for this user.",
            candidate_sql=sql,
        )

    validated_sql = stmt.sql(dialect="postgres")
    return _enforce_limit_string(validated_sql, SQL_AGENT_RESULT_LIMIT)


async def _request_sql_from_llm(
    message: str,
    schema_bundle: SchemaBundle,
    customer_id: str,
    settings: Settings,
    *,
    repair_reason: Optional[str] = None,
    previous_sql: Optional[str] = None,
) -> str:
    schema_context = _truncate_schema_context(schema_bundle.context, SQL_AGENT_SCHEMA_CHAR_BUDGET)
    timeout = SQL_AGENT_REPAIR_TIMEOUT_SECONDS if repair_reason else SQL_AGENT_GENERATION_TIMEOUT_SECONDS
    max_tokens = SQL_AGENT_REPAIR_MAX_TOKENS if repair_reason else SQL_AGENT_GENERATION_MAX_TOKENS
    request_mode = "repair" if repair_reason else "initial"
    logger.info(
        "SQL Agent | Requesting %s SQL from LLM | tables=%s | timeout=%.1fs | max_tokens=%d | schema_chars=%d",
        request_mode,
        schema_bundle.source_tables,
        timeout,
        max_tokens,
        len(schema_context),
    )
    prompt = SQL_GENERATION_PROMPT.format(
        scope_value=customer_id,
        max_limit=SQL_AGENT_RESULT_LIMIT,
        schema_context=schema_context,
        repair_instructions=_build_repair_instructions(repair_reason, previous_sql),
        question=message,
    )
    messages = _build_messages(prompt, message)
    try:
        llm_response = await chat(
            messages,
            settings.LLAMA_URL,
            temperature=0.0,
            seed=42,
            timeout=timeout,
            max_tokens=max_tokens,
            stop=["\n\n\n", "CANNOT_ANSWER"],
        )
    except Exception as exc:
        raise SqlGenerationError(f"LLM request failed: {type(exc).__name__}") from exc
    logger.info("SQL Agent | Raw LLM SQL response (%s):\n%s", request_mode, llm_response)
    logger.info("SQL Agent | Response length: %d chars, first 500 chars: %s", len(llm_response), llm_response[:500])
    return _extract_sql_from_response(llm_response)


async def _check_sql_with_llm(
    message: str,
    candidate_sql: str,
    schema_bundle: SchemaBundle,
    customer_id: str,
    settings: Settings,
) -> str:
    schema_context = _truncate_schema_context(schema_bundle.context, SQL_AGENT_SCHEMA_CHAR_BUDGET)
    prompt = SQL_CHECK_PROMPT.format(
        question=message,
        scope_value=customer_id,
        max_limit=SQL_AGENT_RESULT_LIMIT,
        schema_context=schema_context,
        candidate_sql=candidate_sql,
    )
    messages = _build_messages(prompt, message)
    llm_response = await chat(
        messages,
        settings.LLAMA_URL,
        temperature=0.0,
        seed=42,
        timeout=SQL_AGENT_CHECK_TIMEOUT_SECONDS,
        max_tokens=SQL_AGENT_CHECK_MAX_TOKENS,
        stop=["\n\n\n", "CANNOT_ANSWER"],
    )
    logger.info("SQL Agent | Raw LLM checker response:\n%s", llm_response)
    return _extract_sql_from_response(llm_response)


async def _generate_valid_sql(
    message: str,
    schema_bundle: SchemaBundle,
    customer_id: str,
    settings: Settings,
    *,
    repair_reason: Optional[str] = None,
    previous_sql: Optional[str] = None,
) -> str:
    candidate_sql = await _request_sql_from_llm(
        message,
        schema_bundle,
        customer_id,
        settings,
        repair_reason=repair_reason,
        previous_sql=previous_sql,
    )
    logger.info("SQL Agent | Candidate SQL generated:\n%s", candidate_sql)
    checked_sql = candidate_sql
    try:
        checked_sql = await _check_sql_with_llm(message, candidate_sql, schema_bundle, customer_id, settings)
        logger.info("SQL Agent | Checker SQL generated:\n%s", checked_sql)
    except Exception as exc:
        logger.warning("SQL Agent | Query checker failed, using original SQL | error=%s", exc)
    
    # Auto-fix common scope column type mismatches before validation
    fixed_sql = _auto_fix_scope_column_type_mismatch(checked_sql, schema_bundle, customer_id)
    if fixed_sql != checked_sql:
        logger.info("SQL Agent | Auto-fixed SQL:\n%s", fixed_sql)
    
    validated_sql = _validate_sql_query(fixed_sql, schema_bundle, customer_id)
    logger.info("SQL Agent | Validated SQL ready for execution:\n%s", validated_sql)
    return validated_sql


async def run_sql_agent(
    message: str,
    settings: Settings,
    qdrant: QdrantClient,
    customer_id: str,
    user_id: Optional[int],
    customer_name: Optional[str] = None,
) -> dict[str, Any]:
    start_time = time_module.perf_counter()
    logger.info("SQL Agent | Starting request | message=%r | user_id=%s", message, customer_id)
    logger.info(
        "SQL Agent | Schema retrieval target | vector_db=Qdrant | collection=%s",
        SQL_AGENT_COLLECTION,
    )

    try:
        candidate_schema_bundle = await retrieve_schema_bundle(
            query=message,
            qdrant=qdrant,
            settings=settings,
            top_k=SQL_AGENT_SCHEMA_TOP_K,
        )
        logger.info(
            "SQL Agent | Candidate schema bundle ready | tables=%s | chars=%d",
            candidate_schema_bundle.source_tables,
            len(candidate_schema_bundle.context),
        )
    except SchemaRAGError as exc:
        logger.exception("SQL Agent | Schema RAG failed: %s", exc)
        return {
            "content": "Schema retrieval failed. Please check the schema-embeddingV2 collection is populated.",
            "sql": None,
            "plan": None,
            "metadata": {"error": str(exc), "row_count": 0},
        }

    if not candidate_schema_bundle.tables:
        logger.warning("SQL Agent | Retrieved schema context had no structured table metadata")
        return {
            "content": "I couldn't inspect enough schema metadata to build a safe SQL query.",
            "sql": None,
            "plan": None,
            "metadata": {"error": "Structured schema metadata unavailable", "row_count": 0},
        }

    selected_tables = candidate_schema_bundle.source_tables[:SQL_AGENT_SELECTED_TABLE_LIMIT]
    table_selection_reason: Optional[str] = None
    try:
        selected_tables, table_selection_reason = await _select_relevant_tables(
            message,
            candidate_schema_bundle,
            settings,
        )
        logger.info(
            "SQL Agent | Selected relevant tables | tables=%s | reason=%s",
            selected_tables,
            table_selection_reason,
        )
    except Exception as exc:
        logger.warning("SQL Agent | Table selection failed, using ranked fallback | error=%s", exc)

    schema_bundle = build_schema_bundle_for_tables(selected_tables)
    if not schema_bundle.tables:
        schema_bundle = candidate_schema_bundle
    logger.info(
        "SQL Agent | Working schema bundle ready | tables=%s | chars=%d",
        schema_bundle.source_tables,
        len(schema_bundle.context),
    )

    sql: Optional[str] = None
    rows: list[dict[str, Any]] = []
    repair_reason: Optional[str] = None
    previous_sql: Optional[str] = None
    repair_count = 0
    execution_time_ms = 0.0

    for attempt_index in range(SQL_AGENT_MAX_REPAIR_ATTEMPTS + 1):
        logger.info(
            "SQL Agent | Attempt %d/%d | repair=%s",
            attempt_index + 1,
            SQL_AGENT_MAX_REPAIR_ATTEMPTS + 1,
            bool(repair_reason),
        )
        if repair_reason:
            logger.info("SQL Agent | Repair reason: %s", repair_reason)
        try:
            sql = await _generate_valid_sql(
                message,
                schema_bundle,
                customer_id,
                settings,
                repair_reason=repair_reason,
                previous_sql=previous_sql,
            )
        except SqlGenerationError as exc:
            logger.warning("SQL Agent | SQL generation failed | detail=%s", exc)
            return {
                "content": "I couldn't generate a safe SQL query for that request.",
                "sql": exc.candidate_sql,
                "plan": None,
                "metadata": {"error": str(exc), "row_count": 0, "repair_count": repair_count},
            }
        except SqlValidationError as exc:
            logger.warning("SQL Agent | SQL validation failed | detail=%s", exc)
            if attempt_index >= SQL_AGENT_MAX_REPAIR_ATTEMPTS:
                return {
                    "content": "I couldn't generate a valid SQL query for that request.",
                    "sql": exc.candidate_sql,
                    "plan": None,
                    "metadata": {"error": str(exc), "row_count": 0, "repair_count": repair_count},
                }
            repair_reason = f"Validation error: {exc}"
            previous_sql = exc.candidate_sql
            repair_count += 1
            continue

        exec_start = time_module.perf_counter()
        try:
            logger.info("SQL Agent | Executing SQL:\n%s", sql)
            rows = await _execute_sql(settings.DATABASE_URL, sql, customer_id, user_id)
            execution_time_ms = (time_module.perf_counter() - exec_start) * 1000
            logger.info("SQL Agent | Query executed: %d rows in %.2fms", len(rows), execution_time_ms)
            break
        except Exception as exc:
            logger.warning("SQL Agent | Execution failed | error=%s", exc)
            if attempt_index >= SQL_AGENT_MAX_REPAIR_ATTEMPTS:
                return {
                    "content": "Database error occurred. Please try rephrasing your question.",
                    "sql": sql,
                    "plan": None,
                    "metadata": {"error": str(exc), "row_count": 0, "repair_count": repair_count},
                }
            repair_reason = f"PostgreSQL execution error: {exc}"
            previous_sql = sql
            repair_count += 1
    else:
        return {
            "content": "I couldn't complete that SQL request.",
            "sql": sql,
            "plan": None,
            "metadata": {"error": "Repair loop exhausted", "row_count": 0, "repair_count": repair_count},
        }

    deterministic_content = _format_rows_without_llm(rows)
    results_str = _serialize_rows(rows)
    format_prompt = RESULT_FORMATTING_PROMPT.format(question=message, results=results_str)
    format_messages = _build_messages(format_prompt, message)
    try:
        content = await chat(
            format_messages,
            settings.LLAMA_URL,
            temperature=0.0,
            timeout=SQL_AGENT_FORMAT_TIMEOUT_SECONDS,
            max_tokens=SQL_AGENT_FORMAT_MAX_TOKENS,
        )
        content = (content or deterministic_content).strip()
    except Exception as exc:
        logger.warning("SQL Agent | Formatting failed: %s", exc)
        content = deterministic_content

    total_time_ms = (time_module.perf_counter() - start_time) * 1000
    logger.info("SQL Agent | Complete in %.2fms", total_time_ms)
    return {
        "content": content,
        "sql": sql,
        "plan": None,
        "metadata": {
            "row_count": len(rows),
            "execution_time_ms": round(execution_time_ms, 2),
            "total_time_ms": round(total_time_ms, 2),
            "repair_count": repair_count,
            "schema_tables": schema_bundle.source_tables,
            "candidate_schema_tables": candidate_schema_bundle.source_tables,
            "table_selection_reason": table_selection_reason,
            "customer_name": customer_name,
        },
    }