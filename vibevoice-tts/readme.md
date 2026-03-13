# VibeVoice (Docker) + API

## Step 1: Download the model locally

If you want to use a local model path instead of Hugging Face at runtime:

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

If you skip this, the demo will use `microsoft/VibeVoice-Realtime-0.5B` from Hugging Face by default (requires network on first run).

---

## Step 2: Build the Docker image

From the **repo root** (parent of `vibevoice-tts`):

```bash
docker build -t vibevoice-tts ./vibevoice-tts
```

---

## Step 3: Run the container (with GPU)
```bash
docker run -d \
  --gpus all \
  --ipc=host \
  -p 3000:3000 \
  --name vibevoice \
  vibevoice-tts
```
---

## Step 4: Open the UI

If everything is running correctly, open:

- **UI:** `http://localhost:3000/`

---

## API usage


- `POST /tts` → returns `audio/wav`

Example:

```bash
curl -sS -X POST "http://localhost:3000/tts" \
  -H "Content-Type: application/json" \
  -d '{"text":"Hello from VibeVoice","voice":"en-Carter_man","cfg_scale":1.5}' \
  --output out.wav
```
