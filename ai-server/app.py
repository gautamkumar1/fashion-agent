from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Any, Dict, List, Optional
import ollama
from sentence_transformers import SentenceTransformer
import asyncio
from huggingface_hub import login
import os
import redis
import json
import hashlib

# -------------------------
# HuggingFace Auth
# -------------------------
os.environ["HF_TOKEN"] = "HF_TOKEN_REDACTED"
login(token=os.getenv("HF_TOKEN"))

# -------------------------
# App Init
# -------------------------
app = FastAPI(title="Team AI Server", version="1.0")

# -------------------------
# Redis Cache Init
# -------------------------
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
CACHE_TTL = 3600  # Cache TTL in seconds (1 hour)

try:
    redis_client = redis.Redis(
        host=REDIS_HOST,
        port=REDIS_PORT,
        db=0,
        decode_responses=True,
        socket_connect_timeout=5
    )
    redis_client.ping()
    print(f"Redis connected successfully at {REDIS_HOST}:{REDIS_PORT}")
except Exception as e:
    print(f"Redis connection failed: {e}. Caching will be disabled.")
    redis_client = None

# -------------------------
# Load Embedding Model Once
# -------------------------
print("Loading embedding model...")
embedding_model = SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2")
print("Embedding model loaded")

# -------------------------
# Schemas
# -------------------------
class ChatRequest(BaseModel):
    message: str
    system_prompt: Optional[str] = None
    temperature: float = 0.0
    top_p: float = 0.0
    top_k: int = 1
    seed: int = 42
    max_tokens: int = 256
    stop: Optional[List[str]] = None


class ChatResponse(BaseModel):
    response: str


class EmbedRequest(BaseModel):
    text: List[str]


class EmbedResponse(BaseModel):
    embeddings: List[List[float]]


# -------------------------
# Health Check
# -------------------------
@app.get("/")
def health():
    return {"status": "AI server running"}

# -------------------------
# Cache Helper Functions
# -------------------------
def generate_cache_key(req: ChatRequest) -> str:
    """Generate a unique cache key based on request parameters."""
    cache_data = {
        "message": req.message,
        "system_prompt": req.system_prompt,
        "temperature": req.temperature,
        "top_p": req.top_p,
        "top_k": req.top_k,
        "seed": req.seed,
        "max_tokens": req.max_tokens,
        "stop": req.stop,
    }
    cache_string = json.dumps(cache_data, sort_keys=True)
    cache_hash = hashlib.sha256(cache_string.encode()).hexdigest()
    return f"chat:llama3.1:8b:{cache_hash}"


async def get_cached_response(cache_key: str) -> Optional[str]:
    """Retrieve cached response from Redis."""
    if not redis_client:
        return None
    try:
        loop = asyncio.get_running_loop()
        cached = await loop.run_in_executor(None, redis_client.get, cache_key)
        if cached:
            print(f"Cache HIT for key: {cache_key}")
            return cached
        print(f"Cache MISS for key: {cache_key}")
        return None
    except Exception as e:
        print(f"Cache retrieval error: {e}")
        return None


async def set_cached_response(cache_key: str, response: str) -> None:
    """Store response in Redis cache."""
    if not redis_client:
        return
    try:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            None,
            lambda: redis_client.setex(cache_key, CACHE_TTL, response)
        )
        print(f"Cached response for key: {cache_key}")
    except Exception as e:
        print(f"Cache storage error: {e}")


# -------------------------
# Chat Endpoint (LLAMA)
# -------------------------
@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):

    try:
        # Generate cache key
        cache_key = generate_cache_key(req)
        
        # Check cache first
        cached_response = await get_cached_response(cache_key)
        if cached_response:
            return ChatResponse(response=cached_response)

        # Cache miss - call LLM
        messages = []

        if req.system_prompt:
            messages.append({"role": "system", "content": req.system_prompt})

        messages.append({"role": "user", "content": req.message})

        options: Dict[str, Any] = {
            "temperature": req.temperature,
            "top_p": req.top_p,
            "top_k": req.top_k,
            "seed": req.seed,
            "num_predict": req.max_tokens,
        }
        if req.stop:
            options["stop"] = req.stop

        loop = asyncio.get_running_loop()
        response = await loop.run_in_executor(
            None,
            lambda: ollama.chat(
                model="llama3.1:8b",
                messages=messages,
                options=options,
            ),
        )

        response_text = response["message"]["content"]
        
        # Store in cache
        await set_cached_response(cache_key, response_text)

        return ChatResponse(response=response_text)

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# -------------------------
# Embedding Endpoint
# -------------------------
@app.post("/embed", response_model=EmbedResponse)
async def embed(req: EmbedRequest):

    try:
        loop = asyncio.get_event_loop()

        embeddings = await loop.run_in_executor(
            None,
            lambda: embedding_model.encode(req.text).tolist()
        )

        return EmbedResponse(embeddings=embeddings)

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
