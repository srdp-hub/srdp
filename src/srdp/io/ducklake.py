"""DuckLake catalog settings, connection management, and Dagster IO manager."""

import contextlib
import logging
import time
from pathlib import Path
from typing import Annotated, Literal

import duckdb
import polars as pl
from dagster import (
    InitResourceContext,
    InputContext,
    IOManager,
    MetadataValue,
    OutputContext,
    TableColumn,
    TableSchema,
    io_manager,
)
from pydantic import Field, Secret, StringConstraints, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from srdp.io.storage import StorageBackend

logger = logging.getLogger("srdp.io.ducklake")

CATALOG = "ducklake"
_DEFAULT_SCHEMA = "main"
_OWNER_PREFIX = "dagster asset: "


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


class DuckLakeSettings(BaseSettings):
    """DuckLake catalog settings and the choice of storage backend.

    All fields can be overridden via environment variables prefixed
    with ``DUCKLAKE_`` (e.g. ``DUCKLAKE_PG_HOST``). The ``pg_*`` fields
    locate the Postgres catalog. ``storage_backend`` picks where the data
    files live: ``data_path`` for ``local``, ``S3StorageSettings`` for ``s3``.
    An empty variable counts as unset, so it falls back to the default.

    A catalog keeps the data path it was created with, and its tables point
    at files under it. Switching an existing catalog between ``local`` and
    ``s3`` leaves those tables pointing at the old location, so give the new
    backend a new catalog database (``pg_db``) instead.
    """

    model_config = SettingsConfigDict(
        env_prefix="DUCKLAKE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,  # errors end up in logs and must not echo a password or key
    )

    pg_host: str = Field(default="localhost")
    pg_port: int = Field(default=5432)
    pg_user: str = Field(default="postgres")
    pg_password: str
    pg_db: str = Field(default="ducklake")
    read_only: bool = False

    storage_backend: Literal["local", "s3"] = "local"
    data_path: str = Field(default=".data/ducklake")

    extension_directory: str | None = None

    target_file_size: int | None = None
    parquet_compression: str | None = None
    per_thread_output: bool | None = None

    @property
    def pg_connection_string(self) -> str:
        """Build the libpq connection string for DuckLake metadata.

        Returns:
            A space-separated libpq keyword/value connection string, each value quoted.
        """
        fields = {
            "host": self.pg_host,
            "port": str(self.pg_port),
            "dbname": self.pg_db,
            "user": self.pg_user,
            "password": self.pg_password,
        }
        return " ".join(f"{key}={_libpq_value(value)}" for key, value in fields.items())


def _libpq_value(value: str) -> str:
    """Quote ``value`` for a libpq keyword/value string, escaping backslashes and quotes."""
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


# Compose turns an unset ``${VAR:-}`` into an empty string, which DuckDB would
# read as "use the AWS default". ``env_ignore_empty`` makes an empty variable
# count as unset, and this type also rejects a blank value passed in directly.
_Required = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class S3StorageSettings(BaseSettings):
    """Where and how to reach the bucket that holds the DuckLake data files.

    Read only when ``DUCKLAKE_STORAGE_BACKEND=s3``. Every field can be set via
    an environment variable prefixed with ``DUCKLAKE_S3_`` (e.g.
    ``DUCKLAKE_S3_BUCKET``). Endpoint, URL style and region have no AWS
    fallback on purpose: AWS defaults do not work against Scaleway, Hetzner
    or Garage.

    Each process gets one key pair. The deployment decides whether that is a
    read-only key (query-serving apps) or a writer key (Dagster and dbt).
    """

    model_config = SettingsConfigDict(
        env_prefix="DUCKLAKE_S3_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,  # errors end up in logs and must not echo a password or key
    )

    bucket: _Required
    prefix: str = ""
    endpoint: _Required = Field(description="Bare host[:port], e.g. s3.nl-ams.scw.cloud or garage:3900.")
    url_style: Literal["path", "vhost"]
    region: _Required = Field(description="Region used to sign requests, e.g. nl-ams.")
    use_ssl: bool = True
    key_id: _Required
    secret: Secret[_Required]

    @field_validator("endpoint")
    @classmethod
    def _bare_host(cls, endpoint: str) -> str:
        """Refuse a scheme, because DuckDB builds the URL from ``endpoint`` and ``use_ssl``."""
        if "://" in endpoint:
            msg = "takes a bare host[:port]; choose http or https with DUCKLAKE_S3_USE_SSL"
            raise ValueError(msg)
        return endpoint


# ---------------------------------------------------------------------------
# Storage backend — local filesystem
# ---------------------------------------------------------------------------


class LocalStorageBackend(StorageBackend):
    """Store DuckLake data files on the local filesystem.

    Args:
        base_path: Root directory for file storage. Created automatically
            if it does not exist.
    """

    def __init__(self, base_path: str) -> None:
        """See class docstring for `base_path`."""
        self._base_path = Path(base_path).resolve()
        self._base_path.mkdir(parents=True, exist_ok=True)

    def get_base_path(self) -> str:
        """Return the absolute path to the storage root directory.

        Returns:
            Absolute filesystem path used as DuckLake's DATA_PATH.
        """
        return str(self._base_path)

    def configure_duckdb(self, conn: duckdb.DuckDBPyConnection) -> None:
        """No-op — local filesystem needs no extra DuckDB configuration.

        Args:
            conn: An open DuckDB connection (unused for local storage).
        """


# ---------------------------------------------------------------------------
# Storage backend — S3-compatible object storage
# ---------------------------------------------------------------------------


class S3StorageBackend(StorageBackend):
    """Store DuckLake data files in an S3-compatible bucket.

    Args:
        settings: Bucket, endpoint and key to use.
    """

    def __init__(self, settings: S3StorageSettings) -> None:
        """See class docstring for `settings`."""
        self._s3 = settings

    def get_base_path(self) -> str:
        """Return the ``s3://`` URI of the lake root.

        Returns:
            ``s3://<bucket>/<prefix>/``, or ``s3://<bucket>/`` without a prefix.
        """
        prefix = self._s3.prefix.strip("/")
        path = f"{self._s3.bucket}/{prefix}" if prefix else self._s3.bucket
        return f"s3://{path}/"

    def configure_duckdb(self, conn: duckdb.DuckDBPyConnection) -> None:
        """Load ``httpfs`` and create the S3 secret for this lake.

        The secret is scoped to the lake root, so it is only used for paths
        under ``s3://<bucket>/<prefix>/``.

        Args:
            conn: An open DuckDB connection to configure.
        """
        s3 = self._s3
        load_extension(conn, "httpfs")
        conn.execute(
            "CREATE OR REPLACE SECRET ducklake_s3 ("
            "TYPE s3, "
            f"KEY_ID {_sql_string(s3.key_id)}, "
            f"SECRET {_sql_string(s3.secret.get_secret_value())}, "
            f"ENDPOINT {_sql_string(s3.endpoint)}, "
            f"URL_STYLE {_sql_string(s3.url_style)}, "
            f"REGION {_sql_string(s3.region)}, "
            f"USE_SSL {str(s3.use_ssl).lower()}, "
            f"SCOPE {_sql_string(self.get_base_path())})"
        )
        logger.info("Configured S3 secret for %s (endpoint=%s).", self.get_base_path(), s3.endpoint)


def _sql_string(value: str) -> str:
    """Quote ``value`` as a SQL string literal, doubling embedded quotes."""
    escaped = value.replace("'", "''")
    return f"'{escaped}'"


# ---------------------------------------------------------------------------
# Backend selection
# ---------------------------------------------------------------------------


def get_storage_backend(settings: DuckLakeSettings) -> StorageBackend:
    """Build the storage backend that ``settings.storage_backend`` selects.

    For ``s3`` this reads ``S3StorageSettings`` from the ``DUCKLAKE_S3_*``
    environment, so a missing or empty S3 setting fails here, at startup.

    Args:
        settings: DuckLake settings with the storage choice.

    Returns:
        The configured storage backend.

    Raises:
        pydantic.ValidationError: If ``s3`` is selected and its settings are incomplete.
    """
    if settings.storage_backend == "s3":
        return S3StorageBackend(S3StorageSettings())
    return LocalStorageBackend(settings.data_path)


# ---------------------------------------------------------------------------
# Connection helpers
# ---------------------------------------------------------------------------


def _apply_tuning_options(conn: duckdb.DuckDBPyConnection, settings: DuckLakeSettings) -> None:
    """Write the ``DUCKLAKE_*`` tuning options into the catalog. Only the writer role may do this."""
    tuning: list[tuple[str, int | str | bool]] = []
    if settings.target_file_size is not None:
        tuning.append(("target_file_size", settings.target_file_size))
    if settings.parquet_compression is not None:
        tuning.append(("parquet_compression", settings.parquet_compression))
    if settings.per_thread_output is not None:
        tuning.append(("per_thread_output", settings.per_thread_output))

    for option, value in tuning:
        if isinstance(value, str):
            sql_value = f"'{value}'"
        elif isinstance(value, bool):
            sql_value = str(value).lower()
        else:
            sql_value = str(value)
        conn.execute(f"CALL ducklake_set_option('ducklake', '{option}', {sql_value})")
        logger.info("DuckLake option %s = %s", option, value)


def create_connection(
    settings: DuckLakeSettings,
    backend: StorageBackend | None = None,
) -> duckdb.DuckDBPyConnection:
    """Create a DuckDB connection with the DuckLake catalog attached.

    Installs and loads the DuckLake extension, applies storage-specific DuckDB
    configuration, and attaches the catalog with retry logic to handle
    concurrent init races.

    Args:
        settings: DuckLake settings with PostgreSQL connection details.
        backend: Storage backend to use. Resolved from ``settings`` if not provided.

    Returns:
        A ready-to-use DuckDB connection with the ``ducklake`` catalog attached.

    Raises:
        duckdb.Error: If the catalog cannot be attached after all retries.
    """
    if backend is None:
        backend = get_storage_backend(settings)

    conn = duckdb.connect()
    _attach(conn, settings, backend)
    return conn


def setup_ducklake(
    settings: DuckLakeSettings | None = None,
) -> duckdb.DuckDBPyConnection:
    """Open a DuckDB connection with the DuckLake catalog attached.

    The connection writes nothing to the catalog, so the read-only role can use it.
    ``srdp-setup`` creates the database and the catalog tables beforehand.

    Args:
        settings: Loaded from environment variables if not provided.

    Returns:
        A ready-to-use DuckDB connection with the ``ducklake`` catalog attached.
    """
    if settings is None:
        settings = DuckLakeSettings()
    return create_connection(settings, get_storage_backend(settings))


def attach_catalog(
    conn: duckdb.DuckDBPyConnection,
    settings: DuckLakeSettings,
) -> None:
    """Configure storage, attach the DuckLake catalog and apply the tuning options, for a writer.

    For callers that own the connection, such as the dbt-duckdb plugin in
    ``srdp.io.dbt_plugin``. Code that can open its own connection uses
    ``setup_ducklake`` instead.

    Args:
        conn: An open DuckDB connection.
        settings: DuckLake settings with the catalog and storage details.

    Raises:
        duckdb.Error: If the catalog cannot be attached after all retries.
    """
    _attach(conn, settings, get_storage_backend(settings))
    _apply_tuning_options(conn, settings)


class _CatalogPath(StorageBackend):
    """The data path of a catalog, without opening the storage. It serves ``initialize_catalog`` only."""

    def __init__(self, base_path: str) -> None:
        self._base_path = base_path

    def get_base_path(self) -> str:
        """Return the data path of the catalog."""
        return self._base_path

    def configure_duckdb(self, conn: duckdb.DuckDBPyConnection) -> None:
        """Load ``httpfs`` for an S3 path, because DuckLake checks the path scheme at ``ATTACH``.

        ``ATTACH`` reads no data files, so no S3 key is needed.
        """
        if self._base_path.startswith("s3://"):
            load_extension(conn, "httpfs")


def catalog_data_path(settings: DuckLakeSettings) -> str:
    """Return the data path that ``settings`` select, without creating a directory or needing an S3 key."""
    if settings.storage_backend == "s3":
        # Only the bucket and prefix make the path, so the key is a placeholder.
        unused = "unused"
        return S3StorageBackend(S3StorageSettings(key_id=unused, secret=unused)).get_base_path()
    return str(Path(settings.data_path).resolve())


def initialize_catalog(settings: DuckLakeSettings) -> None:
    """Create the catalog's metadata tables in PostgreSQL, if they do not exist yet.

    A read-only role cannot create these tables, so setup runs this once as the writer role.
    The catalog keeps the data path it is created with, so ``settings`` must name the writer's storage.

    Args:
        settings: DuckLake settings whose ``pg_*`` fields name the writer role.

    Raises:
        duckdb.Error: If the attach fails, for example when the role cannot create tables.
    """
    conn = duckdb.connect()
    try:
        _configure_extension_directory(conn, settings)
        load_extension(conn, "ducklake")
        backend = _CatalogPath(catalog_data_path(settings))
        backend.configure_duckdb(conn)
        _attach_with_retry(conn, _attach_sql(settings, backend), secret=settings.pg_password)
    finally:
        conn.close()
    logger.info("DuckLake catalog '%s' is initialized.", settings.pg_db)


def _attach(conn: duckdb.DuckDBPyConnection, settings: DuckLakeSettings, backend: StorageBackend) -> None:
    """Configure ``backend`` on ``conn`` and attach the catalog with the init-race retry."""
    _prepare_connection(conn, settings, backend)
    _attach_with_retry(conn, _attach_sql(settings, backend), secret=settings.pg_password)
    logger.info("Attached DuckLake catalog (db=%s, data_path=%s).", settings.pg_db, backend.get_base_path())


def _prepare_connection(
    conn: duckdb.DuckDBPyConnection, settings: DuckLakeSettings, backend: StorageBackend
) -> duckdb.DuckDBPyConnection:
    """Load the DuckLake extension and let ``backend`` configure its storage access."""
    _configure_extension_directory(conn, settings)
    load_extension(conn, "ducklake")
    backend.configure_duckdb(conn)
    return conn


def _configure_extension_directory(conn: duckdb.DuckDBPyConnection, settings: DuckLakeSettings) -> None:
    """Point ``conn`` at the extensions baked into the image and stop it from downloading others."""
    if settings.extension_directory is None:
        return
    conn.execute(f"SET extension_directory = {_sql_string(settings.extension_directory)}")
    conn.execute("SET autoinstall_known_extensions = false")


def load_extension(conn: duckdb.DuckDBPyConnection, name: str) -> None:
    """Load a DuckDB extension, installing it first unless ``conn`` may not download extensions.

    With ``DUCKLAKE_EXTENSION_DIRECTORY`` set, the extensions come from the image and
    nothing is downloaded at start. Without it (local development), ``INSTALL`` runs first.

    Args:
        conn: An open DuckDB connection.
        name: The extension name, such as ``ducklake``. It comes from our own code, never from user input.
    """
    if conn.execute("SELECT current_setting('autoinstall_known_extensions')").fetchall()[0][0]:
        conn.execute(f"INSTALL {name}")
    conn.execute(f"LOAD {name}")


def _attach_with_retry(conn: duckdb.DuckDBPyConnection, attach_query: str, secret: str | None = None) -> None:
    """Run ``attach_query`` on ``conn``, retrying when another process is initializing the same catalog.

    The first ``ATTACH`` of a new catalog creates its metadata tables, so two
    processes doing that at once make one of them fail with "already exists".
    The catalog is usable by then, so the loser retries on the same connection.

    DuckDB repeats the connection string in its error, so ``secret`` is masked there.

    Raises:
        duckdb.Error: If the attach fails for another reason, or still races on the last attempt.
    """
    max_attempts = 3
    for attempt in range(1, max_attempts + 1):
        try:
            conn.execute(attach_query)
        except duckdb.Error as exc:
            if "already exists" not in str(exc) or attempt == max_attempts:
                if not secret:
                    raise
                message = str(exc).replace(_libpq_value(secret), "'***'").replace(secret, "***")
                raise type(exc)(message) from None
            logger.warning("DuckLake catalog init race (attempt %d), retrying...", attempt)
            time.sleep(1)
        else:
            return


def _attach_sql(settings: DuckLakeSettings, backend: StorageBackend) -> str:
    """Build the ``ATTACH`` statement for the DuckLake catalog on ``backend``."""
    catalog = _sql_string(f"ducklake:postgres:{settings.pg_connection_string}")
    data_path = _sql_string(backend.get_base_path())
    read_only = ", READ_ONLY" if settings.read_only else ""
    return f"ATTACH {catalog} AS {CATALOG} (DATA_PATH {data_path}, OVERRIDE_DATA_PATH TRUE{read_only})"


# ---------------------------------------------------------------------------
# Dagster IO manager
# ---------------------------------------------------------------------------


def asset_key_path_to_table_ref(asset_key_path: list[str]) -> str:
    """Derive a fully-qualified DuckLake table reference from an asset key path.

    The single naming convention every DuckLake consumer (the IO manager, the
    OpenLineage bridge) must share:

    - ``["orders"]``              → ``ducklake.main.orders``
    - ``["raw", "orders"]``       → ``ducklake.raw.orders``
    - ``["raw", "eu", "orders"]`` → ``ducklake.raw.eu_orders``

    Args:
        asset_key_path: Asset key path segments, e.g. ``["raw", "orders"]``.

    Returns:
        Fully-qualified reference like ``ducklake.raw.orders``.
    """
    if len(asset_key_path) == 1:
        schema, table = _DEFAULT_SCHEMA, asset_key_path[0]
    else:
        schema = asset_key_path[0]
        table = "_".join(asset_key_path[1:])
    return f"{CATALOG}.{schema}.{table}"


def _quote_identifier(name: str) -> str:
    """Quote ``name`` as a SQL identifier, doubling embedded quotes."""
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def _quoted_table_ref(asset_key_path: list[str]) -> str:
    """Return the table reference of an asset key with the schema and table quoted for SQL."""
    catalog, schema, table = asset_key_path_to_table_ref(asset_key_path).split(".", 2)
    return f"{catalog}.{_quote_identifier(schema)}.{_quote_identifier(table)}"


class DuckLakeIOManager(IOManager):
    """Dagster IO manager that persists asset outputs as DuckLake tables.

    Asset key path segments are resolved to a fully-qualified table reference:

    - ``["orders"]``              → ``ducklake.main.orders``
    - ``["raw", "orders"]``       → ``ducklake.raw.orders``
    - ``["raw", "eu", "orders"]`` → ``ducklake.raw.eu_orders``

    Outputs are written as ``CREATE OR REPLACE TABLE``, so a partitioned asset is refused.
    A table records the asset key that wrote it, and another asset cannot replace it.
    Inputs are returned as ``pl.LazyFrame`` — operations are pushed down
    to DuckDB at ``.collect()`` time, enabling DuckLake file pruning.
    """

    def __init__(self, conn: duckdb.DuckDBPyConnection) -> None:
        """Wrap an already-connected DuckDB connection with the `ducklake` catalog attached."""
        self._conn = conn

    def _table_ref(self, asset_key_path: list[str]) -> str:
        return _quoted_table_ref(asset_key_path)

    def _ensure_schema(self, asset_key_path: list[str]) -> None:
        """Create the DuckLake schema of the asset key if it does not already exist."""
        schema = _DEFAULT_SCHEMA if len(asset_key_path) == 1 else asset_key_path[0]
        self._conn.execute(f"CREATE SCHEMA IF NOT EXISTS {CATALOG}.{_quote_identifier(schema)}")

    def _require_same_owner(self, asset_key_path: list[str], owner: str) -> None:
        """Raise ``ValueError`` when another asset key wrote the table. A table without an owner passes."""
        _, schema, table = asset_key_path_to_table_ref(asset_key_path).split(".", 2)
        rows = self._conn.execute(
            "SELECT comment FROM duckdb_tables() WHERE database_name = ? AND schema_name = ? AND table_name = ?",
            [CATALOG, schema, table],
        ).fetchall()
        current = rows[0][0] if rows else None
        if current and current.startswith(_OWNER_PREFIX) and current != owner:
            msg = (
                f"{schema}.{table} belongs to asset {current.removeprefix(_OWNER_PREFIX)}, "
                f"and asset {owner.removeprefix(_OWNER_PREFIX)} maps to the same table. Rename one of them."
            )
            raise ValueError(msg)

    def handle_output(self, context: OutputContext, obj: pl.DataFrame | pl.LazyFrame) -> None:
        """Write a Polars DataFrame or LazyFrame to a DuckLake table.

        Accepts both eager and lazy frames. When a ``pl.LazyFrame`` is provided,
        DuckDB evaluates the query plan internally, so data never fully
        materialises in Python memory.

        Attaches schema and row-count metadata to the output automatically, for
        every asset that goes through this IO manager, regardless of what the
        asset function itself returns — this is the "automatic" half of the
        platform's lineage/observability story; column lineage is the opt-in half
        (see ``srdp.lineage``), since it needs the producing expressions, which
        this method never sees, only the resulting frame.

        Args:
            context: Dagster output context containing the asset key.
            obj: The Polars DataFrame or LazyFrame to persist.

        Raises:
            NotImplementedError: If the asset is partitioned, because a replace would drop the other partitions.
            ValueError: If another asset key already wrote the same table.
        """
        path = list(context.asset_key.path)
        if context.has_asset_partitions:
            msg = f"{context.asset_key.to_user_string()} is partitioned, and DuckLakeIOManager replaces whole tables"
            raise NotImplementedError(msg)
        ref = self._table_ref(path)
        owner = f"{_OWNER_PREFIX}{context.asset_key.to_user_string()}"
        self._ensure_schema(path)
        self._require_same_owner(path, owner)
        self._conn.register("_data", obj)
        try:
            self._conn.execute("BEGIN")
            try:
                self._conn.execute(f"CREATE OR REPLACE TABLE {ref} AS SELECT * FROM _data")  # noqa: S608
                self._conn.execute(f"COMMENT ON TABLE {ref} IS {_sql_string(owner)}")
                self._conn.execute("COMMIT")
            except duckdb.Error:
                with contextlib.suppress(duckdb.Error):  # a failed COMMIT has already ended the transaction
                    self._conn.execute("ROLLBACK")
                raise
        finally:
            self._conn.unregister("_data")

        described = self._conn.sql(f"DESCRIBE {ref}").fetchall()
        row_count = self._conn.sql(f"SELECT COUNT(*) FROM {ref}").fetchall()[0][0]  # noqa: S608

        column_names = [col_name for col_name, *_ in described]
        quoted = [name.replace('"', '""') for name in column_names]
        null_count_exprs = ", ".join(f'COUNT(*) FILTER (WHERE "{q}" IS NULL)' for q in quoted)
        null_counts_row = self._conn.sql(f"SELECT {null_count_exprs} FROM {ref}").fetchall()[0]  # noqa: S608
        null_counts = dict(zip(column_names, null_counts_row, strict=True))

        context.add_output_metadata(
            {
                "dagster/row_count": row_count,
                "dagster/column_schema": TableSchema(
                    columns=[TableColumn(name=col_name, type=col_type) for col_name, col_type, *_ in described],
                ),
                "null_counts": MetadataValue.json(null_counts),
            },
        )
        logger.info("Wrote %d rows to %s.", row_count, ref)

    def load_input(self, context: InputContext) -> pl.LazyFrame:
        """Load a DuckLake table as a Polars LazyFrame.

        Uses DuckDB's ``pl(lazy=True)`` to return a lazy frame with projection
        and filter pushdown support. Operations chained on the result are pushed
        down to DuckDB at ``.collect()`` time, enabling DuckLake file pruning.

        Args:
            context: Dagster input context containing the upstream asset key.

        Returns:
            A lazy view of the table. Call ``.collect()`` to materialise.
        """
        ref = self._table_ref(list(context.asset_key.path))
        result = self._conn.sql(f"SELECT * FROM {ref}").pl(lazy=True)  # noqa: S608
        logger.info("Loaded lazy frame from %s.", ref)
        return result


@io_manager
def ducklake_io_manager(_init_context: InitResourceContext) -> DuckLakeIOManager:
    """Dagster IO manager factory — sets up DuckLake and returns the IO manager.

    Reads configuration from ``DUCKLAKE_*`` environment variables.

    Register under the ``"io_manager"`` key, not a custom one, so it's every
    asset's default rather than an opt-in.
    """
    settings = DuckLakeSettings()
    conn = setup_ducklake(settings)
    _apply_tuning_options(conn, settings)
    return DuckLakeIOManager(conn)
