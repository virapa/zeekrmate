# syntax=docker/dockerfile:1
FROM python:3.12-slim-bookworm AS builder

WORKDIR /build
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN pip install --upgrade pip setuptools wheel

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip wheel --wheel-dir /wheels .

FROM python:3.12-slim-bookworm AS runtime

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp \
    PYTHONPATH=/app/src

RUN groupadd --system --gid 10001 zeekrmate \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin zeekrmate

COPY --from=builder /wheels /wheels
RUN pip install --no-index --find-links=/wheels /wheels/*.whl && rm -rf /wheels

# Keep /app files owned by root:root (read-only to UID 10001) to prevent runtime code tampering
COPY --chown=root:root --chmod=0644 alembic.ini ./
COPY --chown=root:root alembic ./alembic
COPY --chown=root:root --chmod=0755 docker/entrypoint.sh /app/docker/entrypoint.sh

RUN sed -i 's/\r$//' /app/docker/entrypoint.sh && chmod 0755 /app/docker/entrypoint.sh

USER 10001:10001
EXPOSE 4000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:4000/healthz')"

ENTRYPOINT ["/app/docker/entrypoint.sh"]
