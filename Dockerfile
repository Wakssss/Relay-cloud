# Relay Studio Lean Cloud Backend (Hugging Face Spaces / Render / Oracle / Docker)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=7860 \
    RELAY_DATA_DIR=/tmp/relay-data \
    HOME=/tmp/relay-home \
    XDG_CACHE_HOME=/tmp/relay-cache

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    fonts-dejavu-core \
    fonts-liberation \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements-cloud.txt ./
RUN pip install --no-cache-dir -r requirements-cloud.txt

COPY . .
RUN mkdir -p /tmp/relay-data /tmp/relay-home /tmp/relay-cache && \
    chmod -R 777 /tmp/relay-data /tmp/relay-home /tmp/relay-cache /app

EXPOSE 7860

CMD ["sh", "-c", "python app.py --host 0.0.0.0 --port ${PORT:-7860} --data ${RELAY_DATA_DIR:-/tmp/relay-data}"]
