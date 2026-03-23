"""Minimal LLM chat client for intent classification and other LLM calls.

Sends HTTP requests to the configured LLAMA_URL. Supports OpenAI-compatible
payloads (messages array) and parses both OpenAI-style and simple response
formats so you can adapt to your local server (llama.cpp, LiteLLM, Ollama, etc.)
without changing the rest of the code.
"""

import asyncio
import hashlib
import json
import logging
import os
from typing import Any, List, Optional

import httpx
import redis.asyncio as aioredis
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from app.core.config import Settings

logger = logging.getLogger(__name__)

# Default timeout for chat completion
CHAT_TIMEOUT = 60.0
DEFAULT_OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.1:8b")
_shared_client: Optional[httpx.AsyncClient] = None
_shared_client_lock = asyncio.Lock()

# Redis cache configuration
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
CACHE_TTL = 3600  # 1 hour
ISCACHING = os.getenv("ISCACHING", "true").lower() in ("true", "1", "yes")
_redis_client: Optional[aioredis.Redis] = None
_redis_lock = asyncio.Lock()


def _messages_to_llama_format(messages: list[dict[str, str]]) -> dict[str, str]:
    """Convert messages array to { message, system_prompt } for Llama-style APIs.
    When there are multiple turns (conversation history), fold them into the user message
    so the model has full context."""
    system_parts = []
    turns = []
    for m in messages:
        role = (m.get("role") or "").lower()
        content = (m.get("content") or "").strip()
        if not content:
            continue
        if role == "system":
            system_parts.append(content)
        else:
            turns.append((role, content))
    system_prompt = "\n\n".join(system_parts) if system_parts else ""
    if len(turns) <= 1:
        user_message = turns[0][1] if turns else ""
    else:
        history_blob = "\n".join(f"{r}: {c}" for r, c in turns[:-1])
        user_message = f"Previous conversation:\n{history_blob}\n\nCurrent message: {turns[-1][1]}"
    return {"message": user_message, "system_prompt": system_prompt or "You are a helpful assistant."}


async def _get_shared_client() -> httpx.AsyncClient:
    global _shared_client
    if _shared_client is None or _shared_client.is_closed:
        async with _shared_client_lock:
            if _shared_client is None or _shared_client.is_closed:
                _shared_client = httpx.AsyncClient(timeout=CHAT_TIMEOUT)
    return _shared_client


async def _get_redis_client() -> Optional[aioredis.Redis]:
    """Get or create Redis client for caching."""
    if not ISCACHING:
        return None
    
    global _redis_client
    if _redis_client is None:
        async with _redis_lock:
            if _redis_client is None:
                try:
                    _redis_client = await aioredis.from_url(
                        f"redis://{REDIS_HOST}:{REDIS_PORT}",
                        decode_responses=True,
                        socket_connect_timeout=5
                    )
                    await _redis_client.ping()
                    logger.info(f"Redis cache connected at {REDIS_HOST}:{REDIS_PORT}")
                except Exception as e:
                    logger.warning(f"Redis cache unavailable: {e}. Caching disabled.")
                    _redis_client = None
    return _redis_client


def _generate_cache_key(messages: list[dict[str, str]], temperature: float, seed: int, max_tokens: Optional[int], stop: Optional[list[str]]) -> str:
    """Generate cache key from request parameters."""
    cache_data = {
        "messages": messages,
        "temperature": temperature,
        "seed": seed,
        "max_tokens": max_tokens,
        "stop": stop,
        "model": DEFAULT_OLLAMA_MODEL
    }
    cache_string = json.dumps(cache_data, sort_keys=True)
    cache_hash = hashlib.sha256(cache_string.encode()).hexdigest()
    return f"llm:chat:{DEFAULT_OLLAMA_MODEL}:{cache_hash}"


async def _get_cached_response(cache_key: str) -> Optional[str]:
    """Retrieve cached LLM response."""
    if not ISCACHING:
        return None
    
    redis = await _get_redis_client()
    if not redis:
        return None
    try:
        cached = await redis.get(cache_key)
        if cached:
            logger.info(f"Cache HIT: {cache_key[:50]}...")
            return cached
        logger.debug(f"Cache MISS: {cache_key[:50]}...")
        return None
    except Exception as e:
        logger.warning(f"Cache retrieval error: {e}")
        return None


async def _set_cached_response(cache_key: str, response: str) -> None:
    """Store LLM response in cache."""
    if not ISCACHING:
        return
    
    redis = await _get_redis_client()
    if not redis:
        return
    try:
        await redis.setex(cache_key, CACHE_TTL, response)
        logger.debug(f"Cached response: {cache_key[:50]}...")
    except Exception as e:
        logger.warning(f"Cache storage error: {e}")


async def close_shared_chat_client() -> None:
    global _shared_client, _redis_client
    if _shared_client is not None and not _shared_client.is_closed:
        await _shared_client.aclose()
    _shared_client = None
    if _redis_client is not None:
        await _redis_client.close()
        _redis_client = None


async def chat(
    messages: list[dict[str, str]],
    url: str,
    temperature: float = 0.0,
    seed: int = 42,
    timeout: Optional[float] = None,
    max_tokens: Optional[int] = None,
    stop: Optional[list[str]] = None,
) -> str:
    """Send messages to the chat endpoint and return the assistant reply as text.

    Args:
        messages: List of dicts with "role" and "content"
        url: Full URL of the chat API (from settings.LLAMA_URL)
        temperature: Controls randomness (0.0 = deterministic, 1.0 = creative). Default 0.0 for SQL planning.
        seed: Random seed for reproducible sampling when temperature is 0. Default 42.
        timeout: Optional per-request timeout override in seconds.
        max_tokens: Optional maximum output tokens / generation budget.

    Returns:
        The assistant reply content as a string.
    """
    # Check cache first
    cache_key = _generate_cache_key(messages, temperature, seed, max_tokens, stop)
    cached_response = await _get_cached_response(cache_key)
    if cached_response:
        return cached_response
    
    try:
        normalized_url = (url or "").strip().lower()
        is_openai = "/v1/chat/completions" in normalized_url or "openai" in normalized_url
        is_ollama_chat = normalized_url.endswith("/api/chat") or "/api/chat?" in normalized_url

        # Fully deterministic when temperature is 0: top_p=0.0, seed for reproducibility
        top_p = 0.0 if temperature == 0.0 else 0.95

        if is_openai:
            # OpenAI-compatible endpoint (vLLM, LiteLLM, OpenAI itself)
            payload: dict[str, Any] = {
                "messages": messages,
                "model": "default",  # or your model name
                "temperature": temperature,
                "max_tokens": max_tokens or 2048,
                "top_p": top_p,
                "top_k": 1,
                "seed": seed,
            }
            if stop:
                payload["stop"] = stop
        elif is_ollama_chat:
            payload = {
                "model": DEFAULT_OLLAMA_MODEL,
                "messages": messages,
                "stream": False,
                "options": {
                    "temperature": temperature,
                    "top_p": top_p,
                    "top_k": 1,
                    "seed": seed,
                    "num_predict": max_tokens or 2048,
                },
            }
            if stop:
                payload["options"]["stop"] = stop
        else:
            # Llama-style / simple endpoint (llama.cpp server, etc.)
            payload = _messages_to_llama_format(messages)
            payload["temperature"] = temperature
            payload["top_p"] = top_p
            payload["top_k"] = 1
            payload["seed"] = seed
            if max_tokens is not None:
                # Our local AI server maps this to Ollama's num_predict.
                payload["max_tokens"] = max_tokens
            if stop:
                payload["stop"] = stop

        client = await _get_shared_client()
        response = await client.post(url, json=payload, timeout=timeout or CHAT_TIMEOUT)
        response.raise_for_status()
        data = response.json()
    except Exception:
        # Don't cache errors - let the exception propagate
        raise

    # OpenAI-style response parsing
    if "choices" in data and len(data["choices"]) > 0:
        msg = data["choices"][0].get("message") or data["choices"][0]
        content = msg.get("content") if isinstance(msg, dict) else None
        if content is not None:
            result = content.strip() if isinstance(content, str) else str(content)
            # Cache only successful responses
            await _set_cached_response(cache_key, result)
            return result

    # Ollama /api/chat format
    message = data.get("message")
    if isinstance(message, dict) and message.get("content") is not None:
        content = message["content"]
        result = content.strip() if isinstance(content, str) else str(content)
        # Cache only successful responses
        await _set_cached_response(cache_key, result)
        return result

    # Simple format fallback
    for key in ("content", "message", "text", "response", "output"):
        if key in data:
            c = data[key]
            result = (c.strip() if isinstance(c, str) else str(c))
            # Cache only successful responses
            await _set_cached_response(cache_key, result)
            return result

    # If we reach here, response parsing failed - don't cache
    raise ValueError(f"Could not extract assistant content from response: {list(data.keys())}")

def _lc_messages_to_dict(messages: List[BaseMessage]) -> list[dict[str, str]]:
    """Convert LangChain messages to list of role/content dicts for chat()."""
    out: list[dict[str, str]] = []
    for m in messages:
        role = "user"
        if isinstance(m, HumanMessage):
            role = "user"
        elif isinstance(m, AIMessage):
            role = "assistant"
        elif isinstance(m, SystemMessage):
            role = "system"
        content = m.content if isinstance(m.content, str) else str(m.content)
        out.append({"role": role, "content": content})
    return out


class ChatModelViaHTTP(BaseChatModel):
    """LangChain chat model wrapping the existing HTTP chat() endpoint."""

    url: str = Field(description="Full URL of the chat API")
    timeout: float = Field(default=CHAT_TIMEOUT, description="Request timeout in seconds")

    class Config:
        arbitrary_types_allowed = True

    @property
    def _llm_type(self) -> str:
        return "chat_via_http"

    def _generate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Optional[CallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> ChatResult:
        import asyncio

        return asyncio.get_event_loop().run_until_complete(
            self._agenerate(messages, stop, run_manager, **kwargs)
        )

    async def _agenerate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        run_manager: Optional[AsyncCallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> ChatResult:
        msgs = _lc_messages_to_dict(messages)
        content = await chat(msgs, self.url)
        message = AIMessage(content=content)
        return ChatResult(generations=[ChatGeneration(message=message)])


def get_langchain_llm(settings: Settings) -> BaseChatModel:
    """Return a LangChain chat model for use in graph nodes. Supports both OpenAI-compatible and Llama-style APIs."""
    return ChatModelViaHTTP(url=settings.LLAMA_URL, timeout=CHAT_TIMEOUT)
