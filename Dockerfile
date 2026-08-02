FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOUSEHOLD_AGENT_DEPLOYMENT_PROFILE=container \
    HOUSEHOLD_AGENT_BIND_HOST=0.0.0.0 \
    HOUSEHOLD_AGENT_STATE_DIRECTORY=/data \
    HOUSEHOLD_AGENT_DATABASE_URL=sqlite+aiosqlite:////data/household-agent.db

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
COPY migrations ./migrations
RUN pip install --no-cache-dir . && \
    groupadd --system household-agent && \
    useradd --system --gid household-agent --home-dir /data household-agent && \
    mkdir -p /data && chown household-agent:household-agent /data

USER household-agent
VOLUME ["/data"]
EXPOSE 8787
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/health', timeout=2)"
CMD ["household-agent", "serve"]
