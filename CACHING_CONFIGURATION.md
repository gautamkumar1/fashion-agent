# LLM Response Caching Configuration

## Overview

The application supports caching of LLM (Language Model) responses in Redis to improve performance and reduce latency. You can control whether caching is enabled using the `ISCACHING` environment variable.

## Configuration

### Environment Variable

**`ISCACHING`** - Controls whether LLM responses are cached in Redis

- **Type:** Boolean
- **Default:** `true` (caching enabled)
- **Values:**
  - `true`, `1`, or `yes` → Caching **enabled**
  - `false`, `0`, or `no` → Caching **disabled**

### Configuration Files

#### 1. `.env` file

```bash
# LLM Response Caching
ISCACHING=true
```

#### 2. `docker-compose.yml`

The backend service includes the `ISCACHING` environment variable:

```yaml
backend:
  environment:
    ISCACHING: "true"
```

## How It Works

### When Caching is Enabled (`ISCACHING=true`)

1. Before making an LLM request, the system generates a cache key based on:
   - The prompt/messages
   - Temperature setting
   - Seed value
   - Max tokens
   - Stop sequences
   - Model name

2. If a matching cached response exists in Redis:
   - ✅ Returns the cached response immediately (< 100ms)
   - Logs: `Cache HIT: llm:chat:...`

3. If no cached response exists:
   - Makes a request to the LLM (Ollama)
   - Stores the response in Redis with 1-hour TTL
   - Returns the response

### When Caching is Disabled (`ISCACHING=false`)

- All LLM requests bypass the cache
- Every request goes directly to Ollama
- Responses are **not** stored in Redis
- Useful for development, testing, or when you need fresh responses

## Cache Storage

- **Backend:** Redis
- **TTL (Time To Live):** 3600 seconds (1 hour)
- **Key Format:** `llm:chat:{model}:{hash}`
- **Connection:** Configured via `REDIS_HOST` and `REDIS_PORT`

## Benefits of Caching

### Performance Improvements

| Scenario | Without Cache | With Cache |
|----------|---------------|------------|
| SQL Agent Query | 5-10 seconds | < 1 second |
| Intent Classification | 2-3 seconds | < 100ms |
| Table Selection | 10-12 seconds | < 100ms |

### Reduced Load

- Decreases load on Ollama service
- Prevents duplicate processing of identical queries
- Reduces risk of Ollama timeouts from queue buildup

## Use Cases

### Enable Caching (`ISCACHING=true`)

✅ **Recommended for:**
- Production environments
- When users ask similar questions repeatedly
- To improve response times
- To reduce Ollama service load
- When Ollama is running on limited resources

### Disable Caching (`ISCACHING=false`)

✅ **Use when:**
- Testing new prompts or model changes
- Debugging LLM behavior
- Need to ensure fresh responses
- Development/testing environments
- Analyzing non-deterministic model behavior

## Monitoring Cache Performance

### Check Redis Connection

```bash
docker logs ai-fashion-backend 2>&1 | grep "Redis cache"
```

Expected output:
```
[INFO] app.core.llm: Redis cache connected at localhost:6379
```

### Monitor Cache Hits/Misses

```bash
docker logs ai-fashion-backend 2>&1 | grep -E "Cache HIT|Cache MISS" | tail -20
```

### Check Redis Keys

```bash
docker exec -it ai-fashion-redis redis-cli KEYS "llm:chat:*"
```

### View Cache Statistics

```bash
docker exec -it ai-fashion-redis redis-cli INFO stats | grep -E "keyspace_hits|keyspace_misses"
```

## Changing Cache Settings

### To Disable Caching

1. Update `.env`:
   ```bash
   ISCACHING=false
   ```

2. Restart backend:
   ```bash
   docker compose restart backend
   ```

3. Verify in logs:
   ```bash
   docker logs ai-fashion-backend 2>&1 | tail -20
   ```

### To Re-enable Caching

1. Update `.env`:
   ```bash
   ISCACHING=true
   ```

2. Restart backend:
   ```bash
   docker compose restart backend
   ```

3. Verify Redis connection:
   ```bash
   docker logs ai-fashion-backend 2>&1 | grep "Redis cache connected"
   ```

## Troubleshooting

### Cache Not Working

**Symptoms:** All requests take full time, no cache hits

**Checks:**

1. Verify `ISCACHING=true` in `.env`
2. Check Redis is running:
   ```bash
   docker ps | grep redis
   ```
3. Check Redis connection in logs:
   ```bash
   docker logs ai-fashion-backend 2>&1 | grep -i redis
   ```

### Redis Connection Failed

**Error:** `Redis cache unavailable: ...`

**Solutions:**

1. Verify Redis service is running:
   ```bash
   docker compose ps redis
   ```

2. Check Redis host/port settings:
   ```bash
   echo $REDIS_HOST $REDIS_PORT
   ```

3. Test Redis connection:
   ```bash
   docker exec -it ai-fashion-redis redis-cli PING
   ```

## Implementation Details

### Files Modified

1. **`app/core/config.py`**
   - Added `ISCACHING: bool = True` to Settings class

2. **`app/core/llm.py`**
   - Added `ISCACHING` check in `_get_redis_client()`
   - Added `ISCACHING` check in `_get_cached_response()`
   - Added `ISCACHING` check in `_set_cached_response()`

### Cache Key Generation

```python
def _generate_cache_key(messages, temperature, seed, max_tokens, stop):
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
```

## Best Practices

1. **Keep caching enabled in production** for optimal performance
2. **Disable during development** when testing prompt changes
3. **Monitor cache hit rates** to ensure caching is effective
4. **Clear cache** if model or prompts are significantly updated:
   ```bash
   docker exec -it ai-fashion-redis redis-cli FLUSHDB
   ```

## Related Documentation

- [SQL Agent Fix Summary](./SQL_AGENT_FIX_SUMMARY.md) - Background on why caching was improved
- [Redis Configuration](./docker-compose.yml) - Redis service configuration
- [Environment Variables](./.env) - All environment settings

---

**Last Updated:** March 23, 2026
