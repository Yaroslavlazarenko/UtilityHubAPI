FROM python:3.11-slim

# Install ffmpeg and Deno (JS runtime required by yt-dlp EJS for YouTube challenge solving)
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg curl unzip ca-certificates && \
    ARCH="$(dpkg --print-architecture)" && \
    if [ "$ARCH" = "arm64" ]; then DENO_TARGET="aarch64-unknown-linux-gnu"; else DENO_TARGET="x86_64-unknown-linux-gnu"; fi && \
    curl -fsSL "https://github.com/denoland/deno/releases/latest/download/deno-${DENO_TARGET}.zip" -o /tmp/deno.zip && \
    unzip -q /tmp/deno.zip -d /usr/local/bin && \
    chmod +x /usr/local/bin/deno && \
    rm -rf /tmp/deno.zip /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1

WORKDIR /project

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
