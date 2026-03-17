"""Extract curated DDL-style schema + strong user scoping for LLM SQL generation."""

import re
from pathlib import Path

# ================== WHITELIST - ONLY THESE TABLES ARE VISIBLE TO CUSTOMER BOT ==================
ALLOWED_MODELS = {
    # Core user & orders
    "users",
    "orders",
    "order_designs",
    "on_ref_product_tbl",
    # Cart
    "cart_items",
    # Address
    "user_addresses",
    # Support
    "tickets",
    "ticket_resolutions",
    # Notifications
    "notifications",
    # Payments & Gift
    "gift_cards",
    "gift_card_transactions",
    "on_user_cards",
    "on_user_digital_payments",
    # Designer & Bookings
    "designer_profiles",
    "designer_bookings",
    # Wishlist / Saved
    "saved_designs",
    "favorite_designs",
    # Loyalty
    "loyalty_received",
}

# Relations used for JOIN guidance (from_table, from_col, to_table, to_col)
JOIN_RELATIONS: list[tuple[str, str, str, str]] = [
    ("orders",                  "user_id",              "users",                "id"),
    ("order_designs",           "order_id",             "orders",               "id"),
    ("order_designs",           "product_id",           "on_ref_product_tbl",   "id"),
    ("cart_items",              "user_id",              "users",                "id"),
    ("cart_items",              "product_id",           "on_ref_product_tbl",   "id"),
    ("user_addresses",          "user_id",              "users",                "id"),
    ("orders",                  "delivery_address_id",  "user_addresses",       "id"),
    ("tickets",                 "user_id",              "users",                "id"),
    ("tickets",                 "order_id",             "orders",               "id"),
    ("ticket_resolutions",      "ticket_id",            "tickets",              "id"),
    ("gift_cards",              "purchaser_user_id",    "users",                "id"),
    ("gift_card_transactions",  "gift_card_id",         "gift_cards",           "id"),
    ("gift_card_transactions",  "order_id",             "orders",               "id"),
    ("designer_bookings",       "user_id",              "users",                "id"),
    ("designer_profiles",       "user_id",              "users",                "id"),
    ("saved_designs",           "user_id",              "users",                "id"),
    ("favorite_designs",        "user_id",              "users",                "id"),
    ("loyalty_received",        "user_id",              "users",                "id"),
    ("on_user_cards",           "user_id",              "users",                "id"),
    ("on_user_digital_payments","user_id",              "users",                "id"),
    ("notifications",           "user_id",              "users",                "id"),
]


def get_schema_path() -> Path:
    return Path(__file__).resolve().parent.parent.parent / "prisma" / "schema.prisma"


def _prisma_to_sql_type(pt: str) -> str:
    m = {
        "Int":      "INT",
        "BigInt":   "BIGINT",
        "String":   "VARCHAR/TEXT",
        "Boolean":  "BOOLEAN",
        "DateTime": "TIMESTAMP",
        "Decimal":  "NUMERIC(12,2)",
        "Float":    "FLOAT",
        "Json":     "JSONB",
    }
    base = pt.replace("?", "").replace("[]", "")
    return m.get(base, base.upper())


def load_schema_context() -> str:
    path = get_schema_path()
    if not path.exists():
        return _fallback_schema()

    text = path.read_text()
    models = []

    model_pattern = re.compile(r"model\s+(\w+)\s*\{([^}]*)\}", re.DOTALL)
    for m in model_pattern.finditer(text):
        model_name = m.group(1)
        if model_name not in ALLOWED_MODELS:
            continue

        body = m.group(2)
        map_match = re.search(r'@@map\s*\(\s*["\']([^"\']+)["\']\s*\)', body)
        table_name = map_match.group(1) if map_match else model_name.lower()

        field_pattern = re.compile(
            r"^\s*(\w+)\s+([\w\[\]]+?)\s*(\?)?\s*(.*)$", re.MULTILINE
        )
        columns = []
        for f in field_pattern.finditer(body):
            field_name = f.group(1)
            field_type = f.group(2)
            extra = f.group(4).strip()

            if "relation" in extra.lower() or field_type.endswith("[]"):
                continue

            map_m = re.search(r'@map\s*\(\s*["\']([^"\']+)["\']\s*\)', extra)
            col_name = (
                map_m.group(1)
                if map_m
                else re.sub(r'(?<!^)(?=[A-Z])', '_', field_name).lower()
            )

            sql_type = _prisma_to_sql_type(field_type)
            col_str = f"{col_name} ({sql_type})"
            if "@id" in extra or field_name.lower() == "id":
                col_str += " [PK]"
            columns.append(col_str)

        if columns:
            models.append({"table": table_name, "columns": columns})

    return (
        _format_ddl(models)
        + "\n\n"
        + _format_dynamic_relations()
        + "\n\n"
        + _format_user_scoping()
        + "\n\n"
        + _format_examples()
        + "\n\n"
        + _format_time_guidance()
    )


def _format_ddl(models):
    lines = ["PostgreSQL schema (customer chatbot — Onliest platform):", ""]
    for m in models:
        lines.append(f"CREATE TABLE {m['table']} (")
        lines.extend(f"  {col}," for col in m["columns"])
        lines[-1] = lines[-1].rstrip(",")
        lines.append(");")
        lines.append("")
    return "\n".join(lines).strip()


def _format_dynamic_relations():
    lines = ["Relationships (use these JOINs):"]
    for ft, fc, tt, tc in JOIN_RELATIONS:
        lines.append(f"- {ft}.{fc} → {tt}.{tc}")
    lines.append("")
    lines.append("IMPORTANT: For questions about 'my orders', 'what I bought', 'my purchases' →")
    lines.append("ALWAYS start from orders table and JOIN through order_designs → on_ref_product_tbl.")
    return "\n".join(lines)


def _format_user_scoping():
    return """CRITICAL USER SCOPING RULES (NEVER VIOLATE):
This is a customer-facing chatbot. EVERY query MUST be scoped to the current user using the EXACT UUID string from scope_rules.

Required filters:
- orders.user_id = '<user_uuid>'
- cart_items.user_id = '<user_uuid>'
- tickets.user_id = '<user_uuid>'
- gift_cards.purchaser_user_id = '<user_uuid>'
- designer_bookings.user_id = '<user_uuid>'
- saved_designs.user_id = '<user_uuid>'
- notifications.user_id = '<user_uuid>'
- loyalty_received.user_id = '<user_uuid>'
- on_user_cards.user_id = '<user_uuid>'

"my orders", "what did I buy?", "my purchases", "my spending" →
base_table MUST be "orders" + filter on orders.user_id = '<user_uuid>'."""


def _format_examples():
    return """Example query patterns (replace <user_uuid> with literal UUID from scope_rules):

1. Recent orders:
SELECT o.id, o.order_number, o.order_date, o.order_stage
FROM orders o
WHERE o.user_id = '<user_uuid>'
ORDER BY o.order_date DESC LIMIT 10;

2. Total spending:
SELECT SUM(od.amount_paid) AS total_spent
FROM orders o
JOIN order_designs od ON o.id = od.order_id
WHERE o.user_id = '<user_uuid>';

3. Products I ordered:
SELECT od.product_name_snapshot, od.design_type, od.amount_paid, o.order_date
FROM orders o
JOIN order_designs od ON o.id = od.order_id
WHERE o.user_id = '<user_uuid>'
ORDER BY o.order_date DESC LIMIT 20;

4. My support tickets:
SELECT t.ticket_number, t.description, t.status, t.priority, t.created_at
FROM tickets t
WHERE t.user_id = '<user_uuid>'
ORDER BY t.created_at DESC;

5. My cart items:
SELECT ci.design_type, ci.quantity, ci.created_at
FROM cart_items ci
WHERE ci.user_id = '<user_uuid>';

6. My gift cards:
SELECT g.voucher_code, g.amount, g.current_balance, g.status, g.expiry_date
FROM gift_cards g
WHERE g.purchaser_user_id = '<user_uuid>';

7. My designer bookings:
SELECT db.booking_date, db.start_time, db.end_time, db.status, db.price_amount
FROM designer_bookings db
WHERE db.user_id = '<user_uuid>'
ORDER BY db.booking_date DESC;

8. My saved designs:
SELECT sd.design_type, sd.name, sd.notes, sd.created_at
FROM saved_designs sd
WHERE sd.user_id = '<user_uuid>';

9. My loyalty rewards:
SELECT lr.payment_date, lr.design_type, lr.loyalty_amount, lr.bank_name
FROM loyalty_received lr
WHERE lr.user_id = '<user_uuid>'
ORDER BY lr.payment_date DESC;

10. My notifications (unread):
SELECT n.title, n.message, n.created_at
FROM notifications n
WHERE n.user_id = '<user_uuid>' AND n.is_read = false
ORDER BY n.created_at DESC LIMIT 10;

CRITICAL RULES:
- user_id is a UUID string — always quote it: user_id = '<user_uuid>'
- NEVER use user_id without quotes
- For spending/amounts, always JOIN orders → order_designs and SUM(od.amount_paid)
- order_stage values: 'pending', 'confirmed', 'processing', 'shipped', 'delivered', 'cancelled'
- ticket status values: 'open', 'in_progress', 'resolved', 'closed'"""


def _format_time_guidance():
    return """TIME & DATE GUIDANCE (current date: 2026-03-17):

- Last 30 days:  order_date >= '2026-02-15'
- This month:    order_date >= '2026-03-01'
- This year:     order_date >= '2026-01-01'
- Last month:    order_date BETWEEN '2026-02-01' AND '2026-02-28'
- Per month:     DATE_TRUNC('month', o.order_date)

Always use literal dates. Never use NOW() or CURRENT_DATE in generated SQL."""


def _fallback_schema() -> str:
    """Static fallback if prisma/schema.prisma cannot be read."""
    return """PostgreSQL schema (Onliest customer chatbot):

CREATE TABLE users (
  id (VARCHAR/TEXT) [PK],
  first_name (VARCHAR/TEXT),
  last_name (VARCHAR/TEXT),
  email (VARCHAR/TEXT),
  phone_number (VARCHAR/TEXT),
  role (VARCHAR/TEXT),
  is_active (BOOLEAN),
  created_at (TIMESTAMP)
);

CREATE TABLE orders (
  id (VARCHAR/TEXT) [PK],
  user_id (VARCHAR/TEXT),
  order_number (VARCHAR/TEXT),
  order_date (TIMESTAMP),
  order_stage (VARCHAR/TEXT),
  expected_delivery (TIMESTAMP),
  delivery_recipient_name (VARCHAR/TEXT),
  notes (VARCHAR/TEXT),
  created_at (TIMESTAMP)
);

CREATE TABLE order_designs (
  id (VARCHAR/TEXT) [PK],
  order_id (VARCHAR/TEXT),
  design_type (VARCHAR/TEXT),
  product_name_snapshot (VARCHAR/TEXT),
  amount_paid (NUMERIC(12,2)),
  notes (VARCHAR/TEXT),
  created_at (TIMESTAMP)
);

CREATE TABLE on_ref_product_tbl (
  id (VARCHAR/TEXT) [PK],
  name (VARCHAR/TEXT),
  description (VARCHAR/TEXT),
  category (VARCHAR/TEXT),
  is_active (BOOLEAN)
);

CREATE TABLE cart_items (
  id (VARCHAR/TEXT) [PK],
  user_id (VARCHAR/TEXT),
  design_type (VARCHAR/TEXT),
  quantity (INT),
  created_at (TIMESTAMP)
);

CREATE TABLE tickets (
  id (VARCHAR/TEXT) [PK],
  ticket_number (VARCHAR/TEXT),
  user_id (VARCHAR/TEXT),
  order_id (VARCHAR/TEXT),
  description (VARCHAR/TEXT),
  status (VARCHAR/TEXT),
  priority (VARCHAR/TEXT),
  created_at (TIMESTAMP)
);

CREATE TABLE gift_cards (
  id (VARCHAR/TEXT) [PK],
  purchaser_user_id (VARCHAR/TEXT),
  voucher_code (VARCHAR/TEXT),
  amount (NUMERIC(12,2)),
  current_balance (NUMERIC(12,2)),
  status (VARCHAR/TEXT),
  expiry_date (TIMESTAMP)
);

CREATE TABLE designer_bookings (
  id (VARCHAR/TEXT) [PK],
  user_id (VARCHAR/TEXT),
  designer_id (VARCHAR/TEXT),
  booking_date (TIMESTAMP),
  status (VARCHAR/TEXT),
  price_amount (NUMERIC(12,2))
);

CREATE TABLE notifications (
  id (VARCHAR/TEXT) [PK],
  user_id (VARCHAR/TEXT),
  title (VARCHAR/TEXT),
  message (VARCHAR/TEXT),
  is_read (BOOLEAN),
  created_at (TIMESTAMP)
);

CREATE TABLE loyalty_received (
  id (VARCHAR/TEXT) [PK],
  user_id (VARCHAR/TEXT),
  payment_date (TIMESTAMP),
  loyalty_amount (NUMERIC(12,2)),
  design_type (VARCHAR/TEXT)
);

Relationships (use these JOINs):
- orders.user_id → users.id
- order_designs.order_id → orders.id
- cart_items.user_id → users.id
- tickets.user_id → users.id
- tickets.order_id → orders.id
- gift_cards.purchaser_user_id → users.id
- designer_bookings.user_id → users.id
- notifications.user_id → users.id
- loyalty_received.user_id → users.id

CRITICAL: ALWAYS filter by user_id = '<user_uuid>' (UUID string, must be quoted)"""
