FROM dhi.io/python:3.13-dev@sha256:9dc7b0ec94ae2c1ff7565ba3a483ed50db32e5b7f8b98e3dc6c7b87d2382361d AS builder

# One Python for every image: the -dev variant of the runtime base, with uv copied in.
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /uvx /bin/
ENV UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --extra infra --no-install-project \
    && mkdir -p /opt/dagster/dagster_home /app/compute_logs

FROM dhi.io/python:3.13@sha256:b64a5ab167339b90dbf354078c3cb6dd597816537cd7969fd436f65b851bd982

# The Dagster Helm chart starts its pods with /bin/bash -c.
COPY --from=builder /usr/bin/bash /usr/bin/bash
# The chart's DAGSTER_HOME, writable for the non-root user.
COPY --from=builder --chown=65532:65532 /opt/dagster/dagster_home /opt/dagster/dagster_home
COPY --from=builder --chown=65532:65532 /app/compute_logs /app/compute_logs

WORKDIR /app
COPY --from=builder /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH" \
    DAGSTER_HOME="/app/config/dagster"

COPY config/dagster/ /app/config/dagster/

EXPOSE 3000
