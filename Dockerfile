# BI Operations Agent API and web app.
# Build:  docker build -t bi-agent .
# Run:    see deploy/docker-compose.yml and docs/GOING_LIVE.md
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    BI_AGENT_CONTROL_DB=/var/lib/bi-agent/control.db \
    BI_AGENT_WORKSPACE_DIR=/var/lib/bi-agent/workspaces \
    BI_AGENT_BACKUP_DIR=/var/lib/bi-agent/backups

WORKDIR /app

COPY requirements-api.txt constraints.txt ./
RUN pip install -r requirements-api.txt -c constraints.txt

COPY src ./src
COPY config ./config
COPY web ./web
COPY data/README.md ./data/README.md

# The demo data every new workspace starts with is built into the image.
RUN useradd --system --uid 10001 --home /app app \
    && python -m src.bi_agent.seed \
    && mkdir -p /var/lib/bi-agent \
    && chown -R app:app /app/data /var/lib/bi-agent

USER app
VOLUME ["/var/lib/bi-agent"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"

# One process: request limits are counted in memory (see docs/SECURITY.md).
CMD ["uvicorn", "src.bi_agent.api:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-server-header"]
