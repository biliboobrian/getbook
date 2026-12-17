# --- Étape 1 : build du front (PWA) ---
FROM --platform=$BUILDPLATFORM node:22-alpine AS front
WORKDIR /front
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# --- Étape 2 : SearXNG (recherche web des boutons Ebook / Audiobook), version figée ---
FROM python:3.13-slim AS searxng
ARG SEARXNG_REF=8394d4f5bd83c6ef9487d03c2eace3f5b71047f7
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /usr/local/searxng
RUN git init -q . && git fetch -q --depth 1 https://github.com/searxng/searxng "$SEARXNG_REF" \
    && git checkout -q FETCH_HEAD
RUN python -m venv .venv \
    && .venv/bin/pip install --no-cache-dir -r requirements.txt -r requirements-server.txt \
    && .venv/bin/python -m searx.version freeze \
    && rm -rf .git client docs tests

# --- Étape 3 : API Python qui sert aussi le front compilé, SearXNG intégré en interne ---
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 STATIC_DIR=/app/static DATA_DIR=/data \
    DENO_DIR=/tmp/deno \
    SEARXNG_URL=http://127.0.0.1:8888 SEARXNG_SETTINGS_PATH=/etc/searxng/settings.yml
# Deno : moteur JavaScript requis par yt-dlp pour YouTube
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
# ffmpeg : conversion en AAC (.m4a) des fichiers téléchargés par yt-dlp
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
COPY --from=front /front/dist ./static
COPY --from=searxng /usr/local/searxng /usr/local/searxng
COPY searxng/settings.yml /etc/searxng/settings.yml
COPY docker/start.sh /usr/local/bin/start.sh
RUN useradd --create-home appuser && mkdir -p /data && chown appuser /data
USER appuser
# Cache serveur : base SQLite, jaquettes WebP, fichiers téléchargés
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/api/health')"
CMD ["sh", "/usr/local/bin/start.sh"]
