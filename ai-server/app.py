from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Any, Dict, List, Optional
import ollama
from sentence_transformers import SentenceTransformer
import asyncio
from huggingface_hub import login
import os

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
# Chat Endpoint (LLAMA)
# -------------------------
@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):

    try:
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

        return ChatResponse(response=response["message"]["content"])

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
