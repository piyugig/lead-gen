# syntax=docker/dockerfile:1
#
# Lead Generator backend -- production container.
#
# The app resolves its config/ and data/ directories from PROJECT_ROOT, which is
# `Path(__file__).parents[3]` of app/core/constants.py -- i.e. the directory that
# holds backend/ and config/. So the image reproduces that layout at /app, and the
# backend is installed *editable* so `app.__file__` stays in the source tree and
# PROJECT_ROOT still resolves to /app (a normal wheel install would move it into
# site-packages and break the path resolution).
#
# Chromium is bundled for the opt-in Google Maps provider; the default OpenStreetMap
# provider is browser-free. Browsers install to a world-readable path so the
# non-root runtime user can launch them.

FROM python:3.13-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/backend \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# Backend source, then an editable install (deps + the `app` package pointed at the
# source). `--with-deps` apt-installs Chromium's shared libraries (needs root, which
# the build has). This is the slow, cache-worthy layer, so it precedes config.
COPY backend/ /app/backend/
# COPY carries the build context's permissions across unchanged, so a clone made
# under a restrictive umask (077 is a common server default) arrives as 0700
# directories. The container runs as a non-root user, which then cannot read the
# source at all: Python finds `app` as an EMPTY namespace package -- __file__ is
# None, no __init__.py was ever visible -- and every `app.*` import fails with a
# message that points at the module rather than at the permissions. `a+rX` grants
# read to everyone and traverse only where it already applies (directories and
# real executables), so nothing becomes executable that was not.
RUN chmod -R a+rX /app/backend \
    && pip install -e /app/backend \
    && playwright install --with-deps chromium

# Reference config the app reads relative to PROJECT_ROOT (=/app), and the entrypoint.
COPY config/ /app/config/
RUN chmod -R a+rX /app/config
COPY scripts/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
# An explicit mode, not `chmod +x`: `+x` only ADDS the execute bit and leaves the
# read bits at whatever COPY carried over from the build context. The container
# runs as a non-root user, and a script it cannot READ fails as
# "cannot open ... Permission denied" the moment the shebang hands it to sh --
# which reads like a missing file rather than a mode problem. 755 states both
# bits for everyone and cannot inherit a surprise.
RUN chmod 755 /usr/local/bin/docker-entrypoint.sh

# A non-root runtime user that owns the writable data directory (the volume mount).
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /app/data \
    && chown -R appuser:appuser /app/data
USER appuser

# Production defaults. Override per deployment (docker-compose.yml / DEPLOYMENT.md);
# 0.0.0.0 so the container is reachable, production env for JSON logs + no docs.
#
# LG_ALLOW_PUBLIC_BIND=1 acknowledges the app's guard against binding 0.0.0.0 without
# auth: inside a container 0.0.0.0 is the only useful bind, and *host* exposure is
# controlled by the Compose port mapping (127.0.0.1:8000) + your firewall, NOT by this
# flag. Keep the service private until the auth/subscription phases land (DEPLOYMENT.md).
ENV LG_APP__ENVIRONMENT=production \
    LG_SERVER__HOST=0.0.0.0 \
    LG_SERVER__PORT=8000 \
    LG_ALLOW_PUBLIC_BIND=1

EXPOSE 8000

# Liveness only: /health/live answers 200 while the event loop is responsive. The
# full /health (DB, browser) is for readiness -- a busy DB must not restart us.
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/live', timeout=8).status==200 else 1)"]

ENTRYPOINT ["docker-entrypoint.sh"]
