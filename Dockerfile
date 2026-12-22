# The hosted Relay server. Fly.io builds this on its own computers: `fly deploy --ha=false`.
# See planning/plan/hosting.md. Secrets (DATABASE_URL, RELAY_DATA_KEY, ...) come from `fly secrets`, never from this file.

# 1. Build the Relay package: laptops install it from this server (relay_server/downloads.py).
FROM python:3.12-slim AS build
WORKDIR /src
RUN pip install --no-cache-dir build
COPY pyproject.toml ./
COPY relay_core relay_core
COPY relay_server relay_server
COPY relay_cli relay_cli
RUN python -m build --wheel --outdir /downloads

# 2. The server: the same package, with the server's extra parts.
FROM python:3.12-slim
COPY --from=build /downloads /app/downloads
RUN sh -c 'pip install --no-cache-dir "$(ls /app/downloads/relay-*.whl)[server]"' \
    && useradd --create-home --shell /usr/sbin/nologin relay
USER relay
ENV RELAY_HOST=0.0.0.0 \
    RELAY_DOWNLOADS=/app/downloads \
    PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["relay-server"]
