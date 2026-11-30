FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    WHISPER_MODEL=base \
    WHISPER_CACHE_DIR=/app/models

WORKDIR /app

# ffmpeg decodes browser recordings (webm/opus, mp4/aac) for local Whisper STT.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Pre-bake open-source Whisper weights into the image so `docker compose up` works with zero API keys.
# Falls back cleanly if built behind a TLS-intercepting proxy (model loads on first local STT request).
RUN mkdir -p /app/models && (python -c "from faster_whisper import WhisperModel; WhisperModel('base', device='cpu', compute_type='int8', download_root='/app/models')" || echo "Whisper pre-download skipped during build; will load at runtime if needed.")

COPY . .
RUN mkdir -p /app/data

EXPOSE 8000

CMD ["sh", "-c", "python -m alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000"]
