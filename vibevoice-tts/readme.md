# VibeVoice (Docker) + API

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
