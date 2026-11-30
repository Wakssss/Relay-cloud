# Relay Studio Lean Cloud Backend (Render Free / Oracle / Hetzner / Docker)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RELAY_DATA_DIR=/tmp/relay-data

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
RUN mkdir -p /tmp/relay-data

EXPOSE 10000

CMD ["sh", "-c", "python app.py --host 0.0.0.0 --port ${PORT:-8767} --data ${RELAY_DATA_DIR:-/tmp/relay-data}"]
