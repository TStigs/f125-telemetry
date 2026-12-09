# Multi-stage self-hosted F1 Telemetry Hub container
# Serves both the FastAPI REST/SSE backend and built React 19 SPA on :8000,
# plus the F1 25 / F1 26 UDP telemetry listener on :20777/udp.

FROM node:22-alpine AS frontend-builder
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    F1_UDP_HOST=0.0.0.0 \
    F1_UDP_PORT=20777 \
    F1_TELEMETRY_DB_URL=sqlite:////data/db/f1_telemetry_v3.db \
    F1_TELEMETRY_CAPTURES_DIR=/data/captures \
    F1_RAW_CAPTURE_ENABLED=0 \
    F1_FRONTEND_DIST_DIR=/app/frontend/dist \
    F1_DEMO_MODE=0

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ ./backend/
COPY --from=frontend-builder /build/frontend/dist ./frontend/dist

RUN mkdir -p /data/db /data/captures

EXPOSE 8000/tcp
EXPOSE 20777/udp

VOLUME ["/data/db", "/data/captures"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)" || exit 1

CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
