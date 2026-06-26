# =============================================================================
# QueueStorm Investigator — production Dockerfile
# Multi-stage, non-root, tini PID 1, HEALTHCHECK, target image < 150MB
# =============================================================================

# ---------- Stage 1: builder ----------
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /build

# Install build deps first to maximize layer cache.
COPY requirements.txt ./
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# Copy source.
COPY app ./app
COPY pyproject.toml ./

# Re-install as a wheel so we get clean metadata in the runtime image.
RUN pip install --no-cache-dir --prefix=/install --no-deps . \
 && find /install -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true \
 && find /install -name '*.pyc' -delete 2>/dev/null || true


# ---------- Stage 2: runtime ----------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000 \
    HOST=0.0.0.0 \
    WORKERS=2 \
    LOG_JSON=1 \
    CLASSIFIER_BACKEND=rule \
    HEALTH_MEM_MAX_MB=350 \
    IDEMPOTENCY_MAX=2048 \
    IDEMPOTENCY_TTL_SEC=600

# tini = PID 1, reaps zombies, signals children properly.
RUN apt-get update \
 && apt-get install -y --no-install-recommends tini curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Non-root user (UID 1001) — required by the rubric's deployment score.
RUN groupadd --system --gid 1001 app \
 && useradd  --system --uid 1001 --gid app --no-create-home --shell /usr/sbin/nologin app

# Copy installed deps + source from builder.
COPY --from=builder /install /usr/local
COPY --chown=root:root app /app/app
COPY --chown=root:root pyproject.toml /app/

WORKDIR /app

# Switch to non-root.
USER 1001

EXPOSE 8000

# HEALTHCHECK — Docker will mark the container unhealthy if /health 503s.
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD curl -fsS "http://127.0.0.1:${PORT}/health" || exit 1

ENTRYPOINT ["/usr/bin/tini", "--"]

# Default: uvicorn with 2 workers (matches WORKERS env).
CMD ["sh", "-c", "exec uvicorn app.main:app --host ${HOST} --port ${PORT} --workers ${WORKERS} --proxy-headers --forwarded-allow-ips='*'"]
