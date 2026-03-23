# SQL Agent Timeout Issue - Fix Summary

**Date:** March 23, 2026  
**Issue:** SQL Agent taking too long (60+ seconds) and failing to generate queries

---

## Root Causes Identified

### 1. **Ollama Service Stuck/Overloaded** (Primary Issue)
- **Symptom:** Ollama was returning HTTP 500 errors after exactly 12s and 60s timeouts
- **Root Cause:** Ollama service had stuck/queued requests that were preventing new requests from completing
- **Evidence:** Docker logs showed repeated 500 errors at timeout boundaries
- **Fix:** Restarted Ollama service to clear stuck state
- **Status:** ✅ FIXED - SQL agent now completes in ~10 seconds

### 2. **Missing Response Caching** (Secondary Issue)
- **Symptom:** Every LLM request was going to Ollama, even for identical queries
- **Root Cause:** Recent prompt caching implementation (commit 0677b88) was not caching Ollama responses
- **Bug Location:** `app/core/llm.py` lines 238-252
  - Ollama `/api/chat` responses were returned without calling `_set_cached_response()`
  - Only the fallback path was caching responses
- **Impact:** Increased load on Ollama, slower response times
- **Fix:** Added `await _set_cached_response(cache_key, result)` to all response paths:
  - OpenAI-style responses
  - Ollama /api/chat responses  
  - Fallback responses
- **Status:** ✅ FIXED - Responses are now properly cached in Redis

### 3. **Table Selection Issues** (Ongoing)
- **Symptom:** LLM table selector sometimes chooses wrong tables for queries
- **Example:** For "total order amount" query, selected `gift_card_transactions` instead of `order_designs`
- **Impact:** Query generation succeeds but validation fails because required table not in bundle
- **Status:** ⚠️ NEEDS IMPROVEMENT - Currently falls back to ranked selection

---

## Testing Results

### Before Fix:
- ❌ Query: "What are my recent orders?" → Timeout after 60s
- ❌ Query: "How many orders?" → Timeout after 60s
- ❌ Ollama simple test → Timeout after 10s

### After Fix:
- ✅ Query: "What are my recent orders?" → Success in 10s
  ```sql
  SELECT * FROM public.orders WHERE user_id = '...' ORDER BY order_date DESC LIMIT 50;
  ```
- ✅ Query: "How many orders do I have?" → Success in ~7s  
  ```sql
  SELECT COUNT(*) AS total_count FROM public.orders WHERE user_id = '...' LIMIT 50;
  ```
- ⚠️ Query: "What is total amount of my orders?" → Failed validation (table selection issue)
  - Generated SQL was correct but `order_designs` table not in selected bundle

---

## Files Modified

1. **app/core/llm.py**
   - Added caching to Ollama response path (lines 238-243)
   - Added caching to OpenAI response path (lines 230-236)
   - Ensured all response paths call `_set_cached_response()`

---

## Recommendations for Prevention

### Short-term (Immediate):
1. ✅ **Monitor Ollama Health**
   - Add periodic health checks for Ollama service
   - Implement auto-restart if Ollama becomes unresponsive
   
2. ✅ **Cache Monitoring**
   - Verify Redis cache is working properly
   - Monitor cache hit rates

### Medium-term:
3. **Improve Table Selection**
   - Auto-include foreign key referenced tables
   - Improve table selection prompt with better examples
   - Consider using schema relationship graph

4. **Add Circuit Breaker**
   - Implement circuit breaker pattern for Ollama requests
   - Fast-fail after N consecutive timeouts
   - Auto-recover when service is healthy

5. **Timeout Tuning**
   - Current: 12s (table selection), 60s (SQL generation)
   - Consider: Progressive timeout increase or parallel requests

### Long-term:
6. **Upgrade to Faster Model or GPU**
   - Current: llama3.1:8b on CPU is taking 10-14s per request
   - Consider: GPU acceleration or lighter model for faster responses

7. **Request Queuing**
   - Implement proper request queue with concurrency limits
   - Prevent Ollama from getting overloaded

---

## Monitoring Commands

```bash
# Check Ollama status
curl -s http://localhost:11434/api/tags | jq

# Test Ollama response time
time curl -s -X POST http://localhost:11434/api/chat \
  -d '{"model":"llama3.1:8b","messages":[{"role":"user","content":"Hello"}],"stream":false}' \
  | jq -r '.message.content'

# Check Redis cache connections
docker logs ai-fashion-backend 2>&1 | grep "Redis cache"

# Monitor Ollama resource usage
docker stats ollama --no-stream
```

---

## Notes for Future

- The issue was fixed 2 days ago (commit a53ccc7) but recurred, suggesting Ollama periodically gets stuck
- This is likely due to:
  - Accumulated requests in Ollama's queue
  - Memory pressure on the Ollama container
  - Concurrent requests overwhelming the model

- **Prevention Strategy:** Implement health monitoring with auto-restart capability
