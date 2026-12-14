FROM python:3.12-slim AS base
WORKDIR /app

# System deps for lxml (C compilation)
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libxml2-dev libxslt1-dev && \
    rm -rf /var/lib/apt/lists/*

COPY pyproject.toml .
RUN pip install --no-cache-dir .

# Isolated BDU reader for the public JavaScript search form.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/bdu-browsers
RUN groupadd --system bdu && useradd --system -g bdu -M bdu && \
    pip install --no-cache-dir "playwright>=1.50,<2" && \
    python -m playwright install --with-deps --only-shell chromium && \
    chmod -R a+rX /opt/bdu-browsers && rm -rf /var/lib/apt/lists/*

# Replicate plugin/server structure expected by run_server.py
COPY plugin/server/src/ plugin/server/src/
COPY plugin/server/run_server.py plugin/server/run_server.py
COPY run_server.py .

# Verify public sources before replacing the running instance.
COPY plugin/server/check_sources.py plugin/server/check_sources.py
RUN pip install --no-cache-dir --target=/tmp/legal-check "pyOpenSSL>=25,<28" && \
    PYTHONPATH=/tmp/legal-check timeout 150 python -u plugin/server/check_sources.py && \
    rm -rf /tmp/legal-check

# Check BDU availability separately; an upstream outage must not disable other sources.
USER bdu
RUN HOME=/tmp python - <<'PY'
import json
import subprocess
import sys

def consult(data):
    raw = subprocess.check_output(
        [sys.executable, "-I", "plugin/server/src/lib/bdu_public.py", "--check"],
        input=json.dumps(data).encode(), timeout=45,
    )
    return json.loads(raw)

try:
    result = consult({"query": "danno erariale", "archive": "Tutte le banche dati", "limit": 1})
    print("BDU lookup", result.get("error") or len(result["results"]), flush=True)
    url = (result["results"][0]["url"] if result.get("results") else
           "https://banchedati.corteconti.it/documentDetail/LOMBARDIA/SENTENZA/125/2013")
    doc = consult({"url": url})
    print("BDU document", doc.get("error") or len(doc["text"]), flush=True)
except (ValueError, subprocess.SubprocessError) as exc:
    print("BDU check failed", type(exc).__name__)
PY
USER root

ENV LEGAL_PROFILE=full
ENV MCP_TRANSPORT=http
ENV MCP_HOST=0.0.0.0
ENV MCP_PORT=8000
ENV MCP_PATH=/mcp
EXPOSE 8000

# Cache and temp directories
RUN mkdir -p /app/.cache/mcp-legal-it /tmp/mcp-legal-it
ENV MCP_CACHE_DIR=/app/.cache/mcp-legal-it

CMD ["python", "run_server.py"]
