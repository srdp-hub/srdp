FROM dhi.io/python:3.13-dev@sha256:9dc7b0ec94ae2c1ff7565ba3a483ed50db32e5b7f8b98e3dc6c7b87d2382361d AS builder

# One Python for every image: the -dev variant of the runtime base, with uv copied in.
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /uvx /bin/
ENV UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY src/ src/
RUN uv sync --locked --no-dev --extra ducklake --no-editable \
    && mkdir -p /data/ducklake

# Setup creates the DuckLake catalog tables, so it needs the extensions without a download at start.
RUN /app/.venv/bin/python -m srdp.io.extensions /opt/duckdb/extensions

# The runtime stage doesn't need uv.
FROM dhi.io/python:3.13@sha256:b64a5ab167339b90dbf354078c3cb6dd597816537cd7969fd436f65b851bd982

WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
# srdp-setup is the first to mount the ducklake-data volume, which inherits this ownership.
COPY --from=builder --chown=65532:65532 /data/ducklake /data/ducklake
COPY --from=builder /opt/duckdb/extensions /opt/duckdb/extensions

ENV PATH="/app/.venv/bin:${PATH}" \
    DUCKLAKE_EXTENSION_DIRECTORY=/opt/duckdb/extensions

ENTRYPOINT ["python", "-m", "srdp.setup"]
