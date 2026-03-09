FROM pytorch/pytorch:2.3.1-cuda12.1-cudnn8-runtime

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    git \
    ffmpeg \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# Upgrade pip
RUN pip install --upgrade pip

# Clone VibeVoice
RUN git clone https://github.com/microsoft/VibeVoice.git

WORKDIR /app/VibeVoice

# Install VibeVoice
RUN pip install -e .

RUN pip install --no-cache-dir "fastapi>=0.110" "uvicorn[standard]>=0.27" "huggingface_hub>=0.22"

RUN pip install transformers==4.41.2

COPY app.py /app/VibeVoice/demo/web/app.py

EXPOSE 3000

CMD ["python", "demo/vibevoice_realtime_demo.py", "--port", "3000", "--device", "cuda"]