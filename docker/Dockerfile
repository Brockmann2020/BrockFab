FROM python:3.12-slim AS fixture
RUN mkdir /input /job && chown 10001:10001 /job
COPY docker/worker.py factory/providers/fake.py /opt/
USER 10001:10001
WORKDIR /job
ENTRYPOINT ["python3", "-IB", "/opt/worker.py"]

FROM node:22-bookworm-slim AS providers
ARG CODEX_VERSION
ARG CLAUDE_VERSION
RUN test -n "$CODEX_VERSION" && test -n "$CLAUDE_VERSION" && \
    npm install -g "@openai/codex@$CODEX_VERSION" "@anthropic-ai/claude-code@$CLAUDE_VERSION"
COPY --from=python:3.12-slim /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
USER node
WORKDIR /home/node
CMD ["sh", "-c", "codex --version && claude --version"]

FROM providers AS architecture
USER root
RUN mkdir /input /job && chown node:node /job
COPY docker/codex.mjs docker/task.mjs docker/references.mjs docker/relay.mjs /opt/
USER node
WORKDIR /job
ENTRYPOINT ["node", "/opt/codex.mjs"]
CMD ["check"]

# Separate image and login volume. A Claude worker never sees the Codex login.
FROM providers AS claude
USER root
RUN mkdir /input /job && chown node:node /job
COPY docker/claude.mjs docker/task.mjs docker/references.mjs docker/relay.mjs /opt/
USER node
WORKDIR /job
ENTRYPOINT ["node", "/opt/claude.mjs"]
CMD ["check"]
