# media-worker: Python 3.11 + FFmpeg (Debian trixie, com libx264 e zimg) + watchdog + firebase-admin
FROM python:3.11.18-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY process_media.py .

# Usuário comum: no Linux, o dono das pastas input/ e output/ deve ser o UID 1000 (ou ajuste "user:" no compose)
RUN useradd --create-home --uid 1000 worker
USER worker

CMD ["python", "-u", "process_media.py"]
