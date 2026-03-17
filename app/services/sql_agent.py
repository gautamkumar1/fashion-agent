"""Simple SQL Agent: LLM generates SQL directly, no JSON plan nonsense."""

from __future__ import annotations

import decimal
import json
import logging
import re
import time as time_module
import uuid
from datetime import date, datetime, time, timezone
from typing import Any, Optional

import asyncpg
from qdrant_client import QdrantClient

from app.core.config import Settings
from app.core.llm import chat
from app.services.schema_rag import retrieve_schema_context, SchemaRAGError

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------

SQL_GENERATION_PROMPT = """You are a PostgreSQL expert for the Onliest fashion platform. Generate a SELECT query based on the user's question.

=== CRITICAL RULES ===
1. ONLY generate SELECT queries (no INSERT, UPDATE, DELETE, DROP, etc.)
2. ALWAYS filter by user_id = '{user_id}' in the WHERE clause (UUID string — must be quoted)
3. Use these table aliases:
   - orders AS o          (base table for all order queries)
   - order_designs AS od  (line items per order; has product_name_snapshot, amount_paid, design_type)
   - on_ref_product_tbl AS p  (product catalogue; join od.product_id = p.id)
   - cart_items AS ci     (current cart)
   - tickets AS t         (support tickets)
   - ticket_resolutions AS tr  (resolution details)
   - gift_cards AS g      (gift cards purchased by user)
   - gift_card_transactions AS gct  (gift card usage)
   - designer_bookings AS db  (consultation bookings)
   - designer_profiles AS dp  (designer info)
   - saved_designs AS sd  (saved/wishlisted designs)
   - notifications AS n   (notifications)
   - loyalty_received AS lr  (loyalty reward payments)
   - on_user_cards AS uc  (saved credit/debit cards)

=== SCHEMA ===
{schema_context}

=== EXAMPLES ===

User: "Show me my recent orders"
SQL: SELECT o.order_number, o.order_date, o.order_stage FROM orders o WHERE o.user_id = '{user_id}' ORDER BY o.order_date DESC LIMIT 10;

User: "What's my total spending?"
SQL: SELECT SUM(od.amount_paid) AS total_spent FROM orders o JOIN order_designs od ON o.id = od.order_id WHERE o.user_id = '{user_id}';

User: "What did I buy?"
SQL: SELECT od.product_name_snapshot, od.design_type, od.amount_paid, o.order_date FROM orders o JOIN order_designs od ON o.id = od.order_id WHERE o.user_id = '{user_id}' ORDER BY o.order_date DESC LIMIT 20;

User: "What's in my cart?"
SQL: SELECT ci.design_type, ci.quantity, ci.created_at FROM cart_items ci WHERE ci.user_id = '{user_id}';

User: "Show my support tickets"
SQL: SELECT t.ticket_number, t.description, t.status, t.priority, t.created_at FROM tickets t WHERE t.user_id = '{user_id}' ORDER BY t.created_at DESC;

User: "Show my gift cards"
SQL: SELECT g.voucher_code, g.amount, g.current_balance, g.status, g.expiry_date FROM gift_cards g WHERE g.purchaser_user_id = '{user_id}';

User: "Show my designer bookings"
SQL: SELECT db.booking_date, db.start_time, db.end_time, db.status, db.price_amount FROM designer_bookings db WHERE db.user_id = '{user_id}' ORDER BY db.booking_date DESC;

User: "Show my unread notifications"
SQL: SELECT n.title, n.message, n.created_at FROM notifications n WHERE n.user_id = '{user_id}' AND n.is_read = false ORDER BY n.created_at DESC LIMIT 10;

User: "Show my loyalty rewards"
SQL: SELECT lr.payment_date, lr.design_type, lr.loyalty_amount FROM loyalty_received lr WHERE lr.user_id = '{user_id}' ORDER BY lr.payment_date DESC;

=== IMPORTANT ===
- Return ONLY the SQL query, nothing else
- Always end with semicolon
- user_id is a UUID — always quote it: user_id = '{user_id}'
- For order amounts/spending: always JOIN orders → order_designs and use SUM(od.amount_paid)
- gift_cards uses purchaser_user_id (not user_id) for scoping
- order_stage values: 'pending', 'confirmed', 'processing', 'shipped', 'delivered', 'cancelled'
- ONLY use column names that appear in the SCHEMA above. NEVER invent columns like total_order, total_amount, total_price — these do NOT exist. For order totals use SUM(od.amount_paid).
- Keep it simple and readable

User question: {question}

SQL:"""

RESULT_FORMATTING_PROMPT = """You are a friendly customer service assistant.

The user asked: "{question}"

Database results (JSON):
{results}

Write a natural, helpful response (1-3 sentences). Be concise and friendly.
If no results: "I couldn't find any matching records."
Round numbers nicely. Don't mention SQL or technical terms."""

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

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

def _is_safe_select_query(sql: str) -> bool:
    """Validate SQL is a safe SELECT query."""
    sql_normalized = " ".join(sql.strip().split()).upper()
    
    # Must start with SELECT
    if not sql_normalized.startswith("SELECT"):
        return False
    
    # Block dangerous keywords
    dangerous = ["INSERT", "UPDATE", "DELETE", "DROP", "CREATE", "ALTER", "TRUNCATE", "GRANT", "REVOKE"]
    for keyword in dangerous:
        if f" {keyword} " in f" {sql_normalized} ":
            return False
    
    # Must have WHERE clause (to enforce scoping)
    if "WHERE" not in sql_normalized:
        logger.warning("SQL rejected: missing WHERE clause")
        return False
    
    # Must reference user_id in WHERE (UUID-based scoping)
    if "USER_ID" not in sql_normalized:
        logger.warning("SQL rejected: missing user_id filter")
        return False
    
    return True

def _extract_sql(llm_response: str) -> str:
    """Extract SQL from LLM response (handle markdown code blocks)."""
    text = llm_response.strip()
    
    # Remove markdown code blocks
    sql_block_match = re.search(r"```sql\s*(.*?)\s*```", text, re.DOTALL | re.IGNORECASE)
    if sql_block_match:
        return sql_block_match.group(1).strip()
    
    code_block_match = re.search(r"```\s*(.*?)\s*```", text, re.DOTALL)
    if code_block_match:
        return code_block_match.group(1).strip()
    
    # Remove "SQL:" prefix if present
    if text.upper().startswith("SQL:"):
        text = text[4:].strip()
    
    return text

async def _execute_sql(
    database_url: str,
    sql: str,
    user_id: str,
    chatbot_user_id: Optional[int],
) -> list[dict[str, Any]]:
    """Execute SQL with RLS context."""
    conn = await asyncpg.connect(database_url)
    try:
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.user_id', $1, true)", str(user_id))
            await conn.execute(
                "SELECT set_config('app.chatbot_user_id', $1, true)",
                str(chatbot_user_id) if chatbot_user_id is not None else "",
            )
            rows = await conn.fetch(sql)
            return [dict(r) for r in rows]
    finally:
        await conn.close()

def _build_messages(system_prompt: str, user_message: str) -> list[dict]:
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_message},
    ]

# ---------------------------------------------------------------------------
# Main Agent
# ---------------------------------------------------------------------------

async def run_sql_agent(
    message: str,
    settings: Settings,
    qdrant: QdrantClient,
    customer_id: str,        # UUID from users.id in business DB
    user_id: Optional[int],  # chatbot_user.id (internal auth)
    customer_name: Optional[str] = None,
) -> dict[str, Any]:
    """
    Simple SQL Agent: LLM → SQL → Execute → Format
    No complex JSON plans, just direct SQL generation.
    """
    start_time = time_module.perf_counter()
    logger.info(
        "SQL Agent | Starting request | message=%r | user_id=%s",
        message,
        customer_id,
    )
    
    # Step 1: Get schema context via RAG
    try:
        schema_context = await retrieve_schema_context(
            query=message,
            qdrant=qdrant,
            settings=settings,
            top_k=10,
        )
        logger.info("Simple SQL Agent | Schema retrieved: %d chars", len(schema_context))
    except SchemaRAGError as e:
        logger.exception("Simple SQL Agent | Schema RAG failed: %s", e)
        return {
            "content": "Schema retrieval failed. Please check the sql-agent collection is populated.",
            "sql": None,
            "plan": None,
            "metadata": {"error": str(e), "row_count": 0},
        }
    
    # Step 2: Generate SQL directly from LLM
    max_attempts = 3
    sql = None
    last_error = None
    
    for attempt in range(1, max_attempts + 1):
        try:
            logger.info("Simple SQL Agent | Generate attempt %d/%d", attempt, max_attempts)
            
            prompt = SQL_GENERATION_PROMPT.format(
                schema_context=schema_context,
                user_id=customer_id,
                question=message,
            )
            messages = _build_messages(prompt, message)
            
            llm_response = await chat(messages, settings.LLAMA_URL, temperature=0.0, seed=42)
            if not llm_response:
                raise ValueError("LLM returned empty response")
            
            sql = _extract_sql(llm_response)
            logger.info("Simple SQL Agent | Generated SQL:\n%s", sql)

            if not _is_safe_select_query(sql):
                raise ValueError("Generated SQL failed safety validation")
            
            logger.info("Simple SQL Agent | SQL passed validation")
            break
            
        except Exception as e:
            last_error = str(e)
            logger.warning("Simple SQL Agent | Attempt %d failed: %s", attempt, e)
            if attempt == max_attempts:
                return {
                    "content": "I couldn't generate a valid SQL query. Please try rephrasing your question.",
                    "sql": None,
                    "plan": None,
                    "metadata": {"error": last_error, "row_count": 0},
                }
    
    # Step 3: Execute SQL
    exec_start = time_module.perf_counter()
    try:
        rows = await _execute_sql(settings.DATABASE_URL, sql, customer_id, user_id)  # customer_id = UUID
        execution_time_ms = (time_module.perf_counter() - exec_start) * 1000
        logger.info("Simple SQL Agent | Query executed: %d rows in %.2fms", len(rows), execution_time_ms)
    except Exception as e:
        logger.exception("Simple SQL Agent | Execution failed: %s", e)
        return {
            "content": "Database error occurred. Please try rephrasing your question.",
            "sql": sql,
            "plan": None,
            "metadata": {"error": str(e), "row_count": 0},
        }
    
    # Step 4: Format response
    results_str = _serialize_rows(rows)
    format_prompt = RESULT_FORMATTING_PROMPT.format(question=message, results=results_str)
    format_messages = _build_messages(format_prompt, message)
    
    try:
        content = await chat(format_messages, settings.LLAMA_URL, temperature=0.0)
        content = (content or "No results found.").strip()
    except Exception as e:
        logger.warning("Simple SQL Agent | Formatting failed: %s", e)
        content = "No results found." if not rows else f"Found {len(rows)} result(s)."
    
    total_time_ms = (time_module.perf_counter() - start_time) * 1000
    logger.info("Simple SQL Agent | Complete in %.2fms", total_time_ms)
    
    return {
        "content": content,
        "sql": sql,
        "plan": None,
        "metadata": {
            "row_count": len(rows),
            "execution_time_ms": round(execution_time_ms, 2),
            "total_time_ms": round(total_time_ms, 2),
        },
    }
