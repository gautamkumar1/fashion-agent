# AI Server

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
docker run -d --name ollama --gpus all -p 11434:11434 -v ollama:/root/.ollama ollama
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

docker run -d -p 8001:8001 --add-host=host.docker.internal:host-gateway -e OLLAMA_HOST=http://host.docker.internal:11434 ai-server
 
```
