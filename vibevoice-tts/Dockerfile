FROM nvcr.io/nvidia/pytorch:24.07-py3

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

RUN git clone https://github.com/microsoft/VibeVoice.git
WORKDIR /app/VibeVoice
RUN pip install --no-cache-dir -e .[streamingtts]

RUN pip install flash-attn --no-build-isolation

COPY app.py /app/VibeVoice/demo/web/app.py

EXPOSE 3000

CMD ["python", "demo/vibevoice_realtime_demo.py", "--port", "3000", "--device", "cuda"]