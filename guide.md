## Backend (FastAPI)

This repo’s backend is **one FastAPI app** (`app/main.py`) exposing multiple endpoints under **`/api/v1`**:
- **auth**: `/api/v1/auth/*`
- **intent**: `/api/v1/intent`
- **chat**: `/api/v1/chat/*`
- **voice**: `/api/v1/voice/tts`
- **sql-agent**: `/api/v1/sql-agent`

It depends on:
- **PostgreSQL** (Prisma + LangGraph checkpointer)
- **Qdrant** (vector DB; also used for schema-RAG)
- **External LLM HTTP API** (`LLAMA_URL`)
- **External Embedding HTTP API** (`EMBEDDING_URL`)

Note:
- Prisma is still required for the backend database layer (auth, chat/session data, migrations, and related backend DB operations).
- SQL agent currently uses schema v2 (`schema-embeddingV2`) from live Postgres via `load_live_postgres_schema_embeddings_v2.py`.
- SQL agent is not using the old Prisma-schema embedding path.


### Scripts
Link -> https://github.com/Onliest-LLC/AIChatbot/tree/main/scripts
| Script | Use |
|--------|-----|
| `scripts/load_pdf_rag.py` | Ingest PDF/DOCX into Qdrant for RAG |
| `scripts/load_pdfs1_openai_pinecone_rag.py` | Ingest PDFs into Pinecone (OpenAI embeddings) |
| `scripts/load_schema_embeddings.py` | Legacy schema chunks loader (from `schema.prisma`) |
| `scripts/load_live_postgres_schema_embeddings_v2.py` | Read live Postgres schema and update schema embeddings in Qdrant |
| `scripts/load_sql_schema_pinecone.py` | Schema chunks → Pinecone for SQL-agent RAG |
| `scripts/load_csv_data.py` | Load CSVs into Postgres via Prisma |
| `scripts/load_csv_to_mysql.py` | Load CSVs into MySQL |

---

### Installations / prerequisites (shared)

- **Python**: 3.12 recommended (Dockerfile uses `python:3.12-slim`)
- **Docker**: required if you use dockerized Postgres/Qdrant or run the whole stack in containers
- **Node**: only if you run the frontend locally (not required for backend-only)

---

## Run option 1 — Local backend with Uvicorn (backend on host)

Use this when you want **FastAPI running on your machine** (fast iteration), while Postgres/Qdrant run in Docker.

### A) Python install (venv) + deps

From repo root:

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### B) `.env` for local Uvicorn

```bash
cp .env.example .env
```

Minimum required keys (from `.env.example` / `app/core/config.py`):
- `DATABASE_URL`, `SECRET_KEY`, `CORS_ORIGINS`
- `QDRANT_HOST`, `QDRANT_PORT`, `QDRANT_COLLECTION_NAME`
- `LLAMA_URL`
- `EMBEDDING_URL`, `EMBEDDING_DIMENSION`

Suggested local values (Postgres/Qdrant via Docker):

```env
DATABASE_URL=postgresql://ai-fashion:ai-fashion@localhost:5438/ai-fashiondb
QDRANT_HOST=localhost
QDRANT_PORT=6333
LLAMA_URL=http://localhost:8001/chat
EMBEDDING_URL=http://localhost:8001/embed
EMBEDDING_DIMENSION=384
QDRANT_COLLECTION_NAME=pdf_documents
LANGSMITH_TRACING=true
LANGSMITH_ENDPOINT=https://api.smith.langchain.com
LANGSMITH_API_KEY=LANGSMITH_KEY_REDACTED
LANGSMITH_PROJECT=ai-fashion-agent
SECRET_KEY=dd9a15de419cf465529392b494e90fb7
ACCESS_TOKEN_EXPIRE_DAYS=30
OPENAI_API_KEY=OPENAI_KEY_REDACTED
ISVIBEVOICE=true
ISQDRANTDB=false
VIBEVOICE_URL=http://localhost:3000
CORS_ORIGINS=http://localhost:5173
PINECONE_API_KEY=pcsk_5wkXkz_6hh7RcDcy6mSm5sQdPvhb3tRNnfa5fzcvxAnPMkvEwFcNQBJfVTm9y7uKvzyveA

```

### C) Start dependencies (Postgres + Qdrant)

```bash
docker compose up -d postgres qdrant
```

Ports:
- Postgres: `localhost:5438`
- Qdrant: `localhost:6333` (REST) and `localhost:6334` (gRPC)

### D) Migrate DB (create tables)

This is required on first run (and any time you change the Prisma schema for backend tables).

```bash
python -m prisma migrate deploy
```

### E) Load data (first run / when data changes)

Run these from the **repo root**.

#### 1) Load CSVs → Postgres

Loads all CSV files from `data/csv files/` into Postgres.

```bash
python scripts/load_csv_data.py
```

If you add new CSV files/columns, you may need to update the mapping inside `scripts/load_csv_data.py`.

#### 2) Load PDFs → Qdrant (RAG)

Embeds documents from `data/Pdfs1/` and upserts them into Qdrant (RAG collection).

```bash
python scripts/load_pdf_rag.py
```

If you add new document types, update `scripts/load_pdf_rag.py` accordingly.

#### 3) Update SQL-agent schema embeddings from live Postgres

For SQL agent, use the live Postgres loader (v2). It reads your real database schema and updates Qdrant.

You should run this whenever:
- you add a new database
- you add/remove tables
- you add/remove/change columns

Simple rule: if the Postgres schema changes, run this script.

```bash
python scripts/load_live_postgres_schema_embeddings_v2.py
```

`scripts/load_schema_embeddings.py` is legacy (Prisma-file based). Currently, SQL agent uses schema v2 (`schema-embeddingV2`) from `load_live_postgres_schema_embeddings_v2.py`, not the old loader.

### Pinecone note (optional)

If Pinecone already contains the latest embeddings (CSVs + schema + PDFs), you can skip Pinecone-related scripts. Only re-run Pinecone ingestion when you add/update CSVs, schema, or PDFs.
### E) Start backend (Uvicorn)

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8003
```

Backend URL: **`http://localhost:8003`**

---

## Run option 2 — Docker Compose (backend + frontend + db + qdrant + Llama)

Use this when you want **everything containerized**. The stack also runs the **Llama endpoint** via the `ai-server` service (built from `ai-server/Dockerfile`).

### A) `.env` for Docker Compose

```bash
cp .env.example .env
```

Notes:
- Compose uses `env_file: .env`, but also overrides some backend env vars in `docker-compose.yml` (e.g. `DATABASE_URL` pointing to `postgres`, `QDRANT_HOST=qdrant`, and `LLAMA_URL/EMBEDDING_URL` pointing to `host.docker.internal`).
- The backend container runs DB migrations automatically on startup (entrypoint runs `python -m prisma migrate deploy`).

### B) Start the full stack

```bash
docker compose up --build
```

URLs:
- Backend: **`http://localhost:8003`**
- Frontend: **`http://localhost:5173`**

### C) Load data (first run / when data changes)

After the stack is up, run the same ingestion scripts inside the backend container:

```bash
docker compose exec backend python scripts/load_csv_data.py
docker compose exec backend python scripts/load_pdf_rag.py
docker compose exec backend python scripts/load_live_postgres_schema_embeddings_v2.py
```

For SQL agent, only run `load_live_postgres_schema_embeddings_v2.py` for schema updates.

---
## Testing with curl (per API)

Pick the correct base URL:

```bash
# Local backend:
export API_BASE="http://localhost:8003"

# Or if running docker compose (backend service):
# export API_BASE="http://localhost:8003"
```

### Health

```bash
curl -sS "$API_BASE/" | python -m json.tool
curl -sS "$API_BASE/health" | python -m json.tool
```

### Auth API (`/api/v1/auth/*`)

#### Signup

```bash
curl -sS -X POST "$API_BASE/api/v1/auth/signup" \
  -H "Content-Type: application/json" \
  -d '{"email":"test@example.com","password":"test1234","firstname":"Test","lastname":"User"}' \
  | python -m json.tool
```

#### Login (get JWT)

```bash
curl -sS -X POST "$API_BASE/api/v1/auth/login" \
  -H "Content-Type: application/json" \
  -d '{"email":"test@example.com","password":"test1234"}' \
  | python -m json.tool
```

If you have `jq`, you can export the token like:

```bash
export TOKEN="$(curl -sS -X POST "$API_BASE/api/v1/auth/login" \
  -H "Content-Type: application/json" \
  -d '{"email":"test@example.com","password":"test1234"}' | jq -r .access_token)"
```

#### Logout

```bash
curl -sS -X POST "$API_BASE/api/v1/auth/logout" | python -m json.tool
```

### Intent API (`/api/v1/intent`)

```bash
curl -sS -X POST "$API_BASE/api/v1/intent" \
  -H "Content-Type: application/json" \
  -d '{"message":"Show my last 3 orders"}' \
  | python -m json.tool
```

### Chat API (`/api/v1/chat`)

`POST /api/v1/chat` is **guest-allowed** (no JWT required), but authenticated users get the full personalized behavior.

#### Guest chat (no auth)

```bash
curl -sS -X POST "$API_BASE/api/v1/chat" \
  -H "Content-Type: application/json" \
  -d '{"message":"What can you do?"}' \
  | python -m json.tool
```

#### Authenticated chat

```bash
curl -sS -X POST "$API_BASE/api/v1/chat" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"message":"Summarize my recent purchases.","session_id":"my-session-1"}' \
  | python -m json.tool
```

#### Chat history (auth required)

```bash
curl -sS "$API_BASE/api/v1/chat/sessions/my-session-1/history" \
  -H "Authorization: Bearer $TOKEN" \
  | python -m json.tool
```

#### Chat feedback (auth required; may 503 if disabled)

```bash
curl -sS -X POST "$API_BASE/api/v1/chat/feedback" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"session_id":"my-session-1","message_id":"<assistant_message_id>","feedback_type":"DOWN","reason_code":"INCORRECT","correction_text":"Use my last name, not my email.","consent_long_term":false}' \
  | python -m json.tool
```

#### Human handoff (auth required; may 503 if disabled)

```bash
curl -sS -X POST "$API_BASE/api/v1/chat/handoff" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"session_id":"my-session-1","message_id":"<assistant_message_id>","reason_code":"NEEDS_HUMAN","notes":"Please follow up with sizing details."}' \
  | python -m json.tool
```

#### Learning preferences (auth required)

```bash
curl -sS "$API_BASE/api/v1/chat/learning/preferences" \
  -H "Authorization: Bearer $TOKEN" \
  | python -m json.tool

curl -sS -X PUT "$API_BASE/api/v1/chat/learning/preferences" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"long_term_personalization_opt_in":false,"telemetry_learning_opt_in":true}' \
  | python -m json.tool
```

#### Ops / release controls (auth required; may 503 if disabled)

```bash
curl -sS "$API_BASE/api/v1/chat/ops/dashboard?days=7" \
  -H "Authorization: Bearer $TOKEN" \
  | python -m json.tool

curl -sS "$API_BASE/api/v1/chat/ops/release/status" \
  -H "Authorization: Bearer $TOKEN" \
  | python -m json.tool

curl -sS -X POST "$API_BASE/api/v1/chat/ops/release/golden-run" \
  -H "Authorization: Bearer $TOKEN" \
  | python -m json.tool

curl -sS -X POST "$API_BASE/api/v1/chat/ops/release/canary/start" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"canary_percent":10,"experiment_dimension":"wrqs_weights"}' \
  | python -m json.tool

curl -sS -X POST "$API_BASE/api/v1/chat/ops/release/canary/rollback" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"notes":"Manual rollback for testing"}' \
  | python -m json.tool
```

### SQL Agent API (`/api/v1/sql-agent`) (auth required)

```bash
curl -sS -X POST "$API_BASE/api/v1/sql-agent" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"message":"List my last 5 orders."}' \
  | python -m json.tool
```

### Voice API (`/api/v1/voice/tts`)

Returns audio bytes.

```bash
curl -sS -X POST "$API_BASE/api/v1/voice/tts" \
  -H "Content-Type: application/json" \
  -d '{"text":"Hello from the AI fashion agent."}' \
  -o out.mp3
file out.mp3
```

If `ISVIBEVOICE=false`, you must set `OPENAI_API_KEY` or you’ll get `503 OpenAI API not configured`.

---

## Frontend (Vite)

### Run locally

```bash
cd frontend
npm install
```

Optional env (create `frontend/.env`):

```env
VITE_API_URL=http://localhost:8003
```

Start dev server:

```bash
npm run dev
```

Notes:
- The Vite dev server proxies `/api` to `http://localhost:8003` by default (see `frontend/vite.config.ts`).
- If you run the backend on `8003` (Docker), set `VITE_API_URL=http://localhost:8003`.

### Run with Docker Compose

If you run:

```bash
docker compose up --build
```

the frontend is available at **`http://localhost:5173`**.

---

## Open Source

### Runing ollama

This service exposes **Llama 3.1 8B** via FastAPI (chat and embed endpoints). It runs via the main `Dockerfile` and uses an **embedding model** for vector/embed endpoints.

---

## Running Ollama with Docker (Llama 3.1 8B)

### 1. Run Ollama with Docker

```bash
docker build -f dockerfile.ollama -t ollama .
docker run -d \
  --name ollama \
  --gpus all \
  -p 11434:11434 \
  -v ollama:/root/.ollama \
  ollama
```

The `-v ollama:/root/.ollama` volume keeps downloaded models across container restarts.

### 2. Download and run Llama 3.1 8B

```bash
docker exec -it ollama ollama pull llama3.1:8b
docker exec -it ollama ollama run llama3.1:8b  
```

### 3. Run this AI server (FastAPI)

Build and run so it talks to Ollama; Llama 3.1 8B is exposed as `/chat` (and the server uses an embedding model for `/embed`).

```bash
docker build -f Dockerfile -t ai-server .
docker run -d --name ai-server -p 8001:8001 ai-server
```

Chat:

```bash
curl -sS -X POST http://localhost:8001/chat \
  -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"Say hello in one short sentence."}]}' \
  | python -m json.tool
```

Embeddings:

```bash
curl -sS -X POST http://localhost:8001/embed \
  -H "Content-Type: application/json" \
  -d '{"text":["hello world","summer wedding outfit"]}' \
  | python -m json.tool
```


### VibeVoice (Docker) + API

Link -> 

This folder builds a Docker image that:
- Clones Microsoft’s `VibeVoice` repo
- Replaces `demo/web/app.py` with the `app.py` in this folder (adds an HTTP TTS API)
- Runs the official `demo/vibevoice_realtime_demo.py` server (FastAPI + WebSocket UI)

By default, the server listens on **port 3000**.

## Step 1: Download the model locally

1) Install the downloader dependency:

```bash
python3 -m pip install --upgrade huggingface_hub
```

2) Download:

```bash
HF_TOKEN="YOUR_HUGGINGFACE_TOKEN" \
VIBEVOICE_MODEL_DIR="$PWD/vibevoice-model" \
python3 model-download.py
```

## Step 2: Build the Docker image

From the repo root:

```bash
docker build -t vibevoice-tts ./vibevoice-tts
```

## Step 3: Run the container

```bash
docker run -d \
  --gpus all \
  --ipc=host \
  -p 3000:3000 \
  -v "$PWD/vibevoice-model":/model \
  --name vibevoice \
  vibevoice-tts \
  python demo/vibevoice_realtime_demo.py \
  --port 3000 \
  --device cuda \
  --model_path /model
```

## Step 4: Open the UI

If everything is running correctly, open:
- `http://localhost:3000/`

## API usage

This repo’s `app.py` adds a simple HTTP endpoint:

- `POST /tts` → returns `audio/wav`

Example:

```bash
curl -sS -X POST "http://localhost:3000/tts" \
  -H "Content-Type: application/json" \
  -d '{"text":"Hello from VibeVoice","voice":"en-Carter_man","cfg_scale":1.5}' \
  --output out.wav
```
