from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import List, Optional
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

        response = ollama.chat(
            model="llama3.1:8b",
            messages=messages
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
