ARG BUILD_FROM=ghcr.io/home-assistant/aarch64-base-python:3.12-alpine3.21
FROM ${BUILD_FROM}

WORKDIR /opt/household-agent
COPY pyproject.toml README.md ./
COPY src ./src
COPY migrations ./migrations
RUN pip install --no-cache-dir .
COPY deploy/home-assistant-app/rootfs /
RUN chmod +x /etc/services.d/household-agent/run
