"""FastAPI app with Prisma PostgreSQL connection."""

from dotenv import load_dotenv

load_dotenv()  # Load .env before any LangChain/LangGraph code so tracing env vars are available

import logging
from contextlib import asynccontextmanager

# App loggers (e.g. app.graph.nodes) need INFO so SQL/LLM logs appear alongside uvicorn.
_app_log = logging.getLogger("app")
_app_log.setLevel(logging.INFO)
if not _app_log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    )
    _app_log.addHandler(_h)

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from jose import JWTError, jwt
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from prisma import Prisma
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.api.dependencies import get_prisma, get_qdrant
from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.embeddings import close_embedding_http_client
from app.core.llm import close_shared_chat_client
from app.core.qdrant import create_qdrant_client
from app.core.security import ALGORITHM
from app.core.vector_store import (
    QdrantVectorStore,
    create_pinecone_vector_store,
)
from app.graph.graph import build_graph
from app.services.sql_agent import close_db_pool

logger = logging.getLogger(__name__)
prisma = Prisma(auto_register=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Connect to PostgreSQL and Qdrant on startup, init LangGraph checkpointer, disconnect on shutdown."""
    await prisma.connect()
    app.state.prisma = prisma
    qdrant = create_qdrant_client()
    app.state.qdrant = qdrant

    settings = get_settings()
    if settings.ISQDRANTDB:
        vector_store = QdrantVectorStore(settings, qdrant)
        logger.info("RAG vector store: Qdrant")
    else:
        vector_store = create_pinecone_vector_store(settings)
        logger.info("RAG vector store: Pinecone (namespace=%s)", settings.PINECONE_NAMESPACE)

    async with AsyncPostgresSaver.from_conn_string(settings.DATABASE_URL) as checkpointer:
        await checkpointer.setup()
        graph = build_graph(settings, qdrant, vector_store, checkpointer)
        app.state.graph = graph
        try:
            yield
        finally:
            await close_db_pool()
            await close_shared_chat_client()
            await close_embedding_http_client()
            if prisma.is_connected():
                await prisma.disconnect()
            qdrant.close()


app = FastAPI(
    title="AI Fashion Agent API",
    version="1.0.0",
    lifespan=lifespan,
)

# Auth: paths under /api/v1 that do not require JWT
API_V1_AUTH_PATHS = ("/api/v1/auth/login", "/api/v1/auth/signup", "/api/v1/auth/logout")
API_V1_GUEST_ALLOWED = {
    ("POST", "/api/v1/chat"),
    ("POST", "/api/v1/chat/"),
    ("POST", "/api/v1/voice/tts"),
}


class AuthMiddleware(BaseHTTPMiddleware):
    """Return 401 for /api/v1 requests without valid Bearer token (except auth paths)."""

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api/v1") or any(path.startswith(p) for p in API_V1_AUTH_PATHS):
            return await call_next(request)
        if (request.method.upper(), path) in API_V1_GUEST_ALLOWED:
            return await call_next(request)
        auth = request.headers.get("Authorization")
        if not auth or not auth.startswith("Bearer "):
            return JSONResponse(
                status_code=401,
                content={"detail": "Not authenticated"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        token = auth[7:].strip()
        settings = get_settings()
        try:
            payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[ALGORITHM])
            if payload.get("sub") is None:
                raise ValueError("missing sub")
        except (JWTError, ValueError):
            return JSONResponse(
                status_code=401,
                content={"detail": "Could not validate credentials"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        return await call_next(request)


app.add_middleware(AuthMiddleware)

# With allow_credentials=True, browsers reject allow_origins="*"; use explicit origins from config.
_cors_origins = [o.strip() for o in get_settings().CORS_ORIGINS.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins if _cors_origins else ["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router, prefix="/api/v1")


@app.get("/")
async def root():
    return {"status": "ok", "database": "prisma-postgres"}


@app.get("/health")
async def health(request: Request):
    """Check PostgreSQL and Qdrant connectivity."""
    qdrant_ok = False
    try:
        request.app.state.qdrant.get_collections()
        qdrant_ok = True
    except Exception:
        pass
    return {
        "database_connected": prisma.is_connected(),
        "qdrant_connected": qdrant_ok,
    }
