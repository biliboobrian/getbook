# --- Étape 1 : build du front (PWA) ---
FROM --platform=$BUILDPLATFORM node:22-alpine AS front
WORKDIR /front
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- Étape 2 : API Python qui sert aussi le front compilé ---
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 STATIC_DIR=/app/static DATA_DIR=/data \
    DENO_DIR=/tmp/deno
# Deno : moteur JavaScript requis par yt-dlp pour YouTube
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
# ffmpeg : conversion en AAC (.m4a) des fichiers téléchargés par yt-dlp
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
COPY --from=front /front/dist ./static
RUN useradd --create-home appuser && mkdir -p /data && chown appuser /data
USER appuser
# Cache serveur : base SQLite, jaquettes WebP, fichiers téléchargés
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/api/health')"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
