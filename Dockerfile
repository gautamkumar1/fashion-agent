# -----------------------------------------------------------------------------
# Stage 1: Builder — install deps, generate Prisma client
# -----------------------------------------------------------------------------
FROM python:3.12-slim AS builder

WORKDIR /app

# Install build deps only when needed (e.g. for psycopg/bcrypt)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Create venv and install Python deps (layer cached when requirements unchanged)
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# Generate Prisma client; use /app for HOME so cache is under /app (copyable to runtime)
COPY prisma prisma
ENV HOME=/app
RUN python -m prisma generate

# Application code and artifacts (schema snapshot)
COPY app app
COPY artifacts artifacts

# -----------------------------------------------------------------------------
# Stage 2: Runtime — minimal image, non-root user
# -----------------------------------------------------------------------------
FROM python:3.12-slim AS runtime

WORKDIR /app

# Runtime deps: libpq5 for PostgreSQL client, libatomic1 for Node (Prisma migrate uses Node internally)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    libatomic1 \
    && rm -rf /var/lib/apt/lists/*

# Non-root user for security
RUN groupadd --gid 1000 app \
    && useradd --uid 1000 --gid app --shell /bin/bash --create-home app

# Copy venv, app, Prisma client, Prisma query-engine cache, and artifacts (schema snapshot)
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /app/app /app/app
COPY --from=builder /app/prisma /app/prisma
COPY --from=builder /app/.cache /app/.cache
COPY --from=builder /app/artifacts /app/artifacts

# Entrypoint runs migrations then execs CMD (so DB has tables on first deploy / VPS)
COPY scripts/docker-entrypoint.sh /app/scripts/docker-entrypoint.sh
# Strip CRLF so script runs on Linux (avoids "bash\r: No such file or directory")
RUN sed -i 's/\r$//' /app/scripts/docker-entrypoint.sh

ENV PATH="/opt/venv/bin:$PATH" \
    HOME=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Ensure app can read Prisma client and cache; make query-engine and entrypoint executable
RUN chown -R app:app /app \
    && chmod +x /app/scripts/docker-entrypoint.sh \
    && find /app/.cache -name 'query-engine-*' -type f -exec chmod +x {} \;

USER app

EXPOSE 8003

# Health check (relies on /health endpoint)
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8003/health')" || exit 1

ENTRYPOINT ["/app/scripts/docker-entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8003"]
