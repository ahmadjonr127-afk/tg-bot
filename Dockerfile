FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# ffmpeg + ffprobe for audio/video processing; nodejs for yt-dlp YouTube EJS challenges
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    nodejs \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --upgrade pip \
    && pip install -r requirements.txt \
    && pip install --upgrade "yt-dlp[default,curl-cffi]"

COPY . .

RUN mkdir -p /app/temp/cache /app/data

CMD ["python", "main.py"]
