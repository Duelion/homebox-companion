# Stage 1: Node 26.15.1 uses Alpine 3.25 on the build host. Only static assets enter the Debian runtime.
FROM --platform=$BUILDPLATFORM node:26.15.1-alpine3.25@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33 AS frontend-builder
WORKDIR /app/frontend
COPY frontend/package*.json ./
RUN npm ci --no-progress
COPY frontend/ ./
RUN npm run build --silent

# Stage 2: Python runtime
FROM python:3.14.11-slim@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0
WORKDIR /app

# Install curl for health checks and uv for dependency management
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

# Install uv
COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /uvx /usr/local/bin/

# Create the runtime user before copying application files so dependency and
# application layers are owned without a recursive ownership pass.
RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /app/data/config /app/config \
    && ln -s /app/data/config/field_preferences.json /app/config/field_preferences.json \
    && chown appuser:appuser /app /app/data /app/data/config /app/config
ENV HOME=/home/appuser
ENV UV_CACHE_DIR=/home/appuser/.cache/uv
USER appuser

# Copy Python project files for dependency installation
COPY --chown=appuser:appuser pyproject.toml uv.lock ./

# Install external dependencies first (cached)
RUN uv sync --locked --no-dev --no-install-project --quiet

# Copy source code
COPY --chown=appuser:appuser src/ ./src/
COPY --chown=appuser:appuser server/ ./server/

# Final sync to install the project itself
RUN uv sync --locked --no-dev --quiet

# Copy built frontend to server static directory
COPY --chown=appuser:appuser --from=frontend-builder /app/frontend/build ./server/static/

# Expose the default port
EXPOSE 8000

# Set default environment variables
ENV HBC_SERVER_HOST=0.0.0.0
ENV HBC_SERVER_PORT=8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:8000/api/version || exit 1

# Run the server
CMD ["uv", "run", "--no-sync", "python", "-m", "server.app"]
