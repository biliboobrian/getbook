#!/bin/sh
# Démarrage du conteneur : SearXNG intégré (recherche Ebook / Audiobook) puis l'API getbook.
set -e

INTERNAL_SEARXNG=http://127.0.0.1:8888

# SearXNG intégré : lancé seulement si getbook l'utilise (SEARXNG_URL par défaut).
# SEARXNG_URL vers une autre instance, ou vide, le désactive.
if [ "${SEARXNG_URL-}" = "$INTERNAL_SEARXNG" ]; then
    # Clé secrète : celle fournie, sinon une clé aléatoire à chaque démarrage (instance privée)
    SEARXNG_SECRET="${SEARXNG_SECRET:-$(python -c 'import secrets; print(secrets.token_hex(32))')}"
    SEARXNG_CONTACT_URL="${SEARXNG_CONTACT_URL:-${CONTACT:-}}"
    export SEARXNG_SECRET SEARXNG_CONTACT_URL
    (
        cd /usr/local/searxng
        # relancé s'il s'arrête : l'API continue de tourner pendant ce temps
        while :; do
            .venv/bin/granian --interface wsgi --host 127.0.0.1 --port 8888 \
                --blocking-threads 4 searx.webapp:app || true
            echo "SearXNG arrêté, redémarrage dans 5 s" >&2
            sleep 5
        done
    ) &
fi

exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers
