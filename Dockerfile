# FreightLens MCP server as a container. Runs the HTTP transport on port 8765.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Only the package itself: no tests, no .env, no venv. Settings and secrets arrive at run time.
COPY pyproject.toml ./
COPY src ./src
RUN pip install --only-binary=cryptography . \
    && useradd --create-home --uid 10001 app

USER app

ENV MCP_TRANSPORT=http \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=8765
EXPOSE 8765

HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz')"

CMD ["freightlens-mcp"]
