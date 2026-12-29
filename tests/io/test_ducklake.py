from pathlib import Path
from typing import cast

import duckdb
import pytest
from pydantic import ValidationError

from srdp.io.ducklake import (
    DuckLakeSettings,
    LocalStorageBackend,
    S3StorageBackend,
    S3StorageSettings,
    _attach_with_retry,
    _configure_extension_directory,
    catalog_data_path,
    get_storage_backend,
    initialize_catalog,
    load_extension,
)

S3 = {
    "bucket": "lake",
    "prefix": "dev",
    "endpoint": "s3.nl-ams.scw.cloud",
    "url_style": "path",
    "region": "nl-ams",
    "key_id": "SCWREADER",
    "secret": "reader-secret",
}


def _settings(**overrides) -> DuckLakeSettings:
    return DuckLakeSettings(_env_file=None, pg_password="pw", **overrides)  # noqa: S106  # throwaway test value


def _s3_settings(**overrides: str) -> S3StorageSettings:
    return S3StorageSettings.model_validate({**S3, **overrides})


def _s3_backend(**overrides: str) -> S3StorageBackend:
    return S3StorageBackend(_s3_settings(**overrides))


def _invalid_fields(exc: pytest.ExceptionInfo[ValidationError]) -> set[str]:
    return {str(error["loc"][0]) for error in exc.value.errors()}


# Backend selection


def test_local_is_the_default_backend(tmp_path):
    backend = get_storage_backend(_settings(data_path=str(tmp_path / "lake")))

    assert isinstance(backend, LocalStorageBackend)
    assert backend.get_base_path() == str(tmp_path / "lake")


def test_s3_backend_reads_its_settings_from_the_ducklake_s3_environment(monkeypatch):
    for key, value in S3.items():
        monkeypatch.setenv(f"DUCKLAKE_S3_{key.upper()}", value)

    backend = get_storage_backend(_settings(storage_backend="s3"))

    assert isinstance(backend, S3StorageBackend)
    assert backend.get_base_path() == "s3://lake/dev/"


def test_s3_backend_refuses_to_start_without_its_settings():
    with pytest.raises(ValidationError) as exc:
        get_storage_backend(_settings(storage_backend="s3"))

    assert _invalid_fields(exc) == {"bucket", "endpoint", "url_style", "region", "key_id", "secret"}


def test_an_empty_storage_backend_in_the_environment_means_local(monkeypatch, tmp_path):
    monkeypatch.setenv("DUCKLAKE_STORAGE_BACKEND", "")

    backend = get_storage_backend(_settings(data_path=str(tmp_path / "lake")))

    assert isinstance(backend, LocalStorageBackend)


# S3 settings


@pytest.mark.parametrize("value", ["", "  "])
@pytest.mark.parametrize("field", ["bucket", "endpoint", "region", "key_id", "secret"])
def test_s3_treats_a_blank_setting_as_missing(field, value):
    """Compose's ``${VAR:-}`` passes an empty string; DuckDB would read it as "use the AWS default"."""
    with pytest.raises(ValidationError) as exc:
        _s3_settings(**{field: value})

    assert _invalid_fields(exc) == {field}


@pytest.mark.parametrize("field", ["bucket", "endpoint", "url_style", "region", "key_id", "secret"])
def test_s3_treats_an_empty_required_setting_in_the_environment_as_missing(monkeypatch, field):
    for key, value in S3.items():
        monkeypatch.setenv(f"DUCKLAKE_S3_{key.upper()}", value)
    monkeypatch.setenv(f"DUCKLAKE_S3_{field.upper()}", "")

    with pytest.raises(ValidationError) as exc:
        S3StorageSettings(_env_file=None)

    assert _invalid_fields(exc) == {field}


def test_s3_falls_back_to_the_default_for_an_empty_optional_setting_in_the_environment(monkeypatch):
    for key, value in S3.items():
        monkeypatch.setenv(f"DUCKLAKE_S3_{key.upper()}", value)
    monkeypatch.setenv("DUCKLAKE_S3_USE_SSL", "")

    assert S3StorageSettings(_env_file=None).use_ssl is True


def test_s3_secret_is_stripped_like_the_key_id():
    """A pasted ``.env`` line can carry a trailing space or newline, which S3 would reject as a bad signature."""
    settings = _s3_settings(key_id=" SCWREADER ", secret=" reader-secret\n")  # noqa: S106  # throwaway test value

    assert settings.key_id == "SCWREADER"
    assert settings.secret.get_secret_value() == "reader-secret"


def test_s3_endpoint_with_a_scheme_is_refused():
    with pytest.raises(ValidationError, match="DUCKLAKE_S3_USE_SSL") as exc:
        _s3_settings(endpoint="https://s3.nl-ams.scw.cloud")

    assert _invalid_fields(exc) == {"endpoint"}


# S3 backend


@pytest.mark.parametrize(
    ("prefix", "base_path"), [("dev", "s3://lake/dev/"), ("", "s3://lake/"), ("/dev/", "s3://lake/dev/")]
)
def test_s3_base_path_is_bucket_and_prefix(prefix, base_path):
    assert _s3_backend(prefix=prefix).get_base_path() == base_path


def _s3_secrets(conn) -> list[dict[str, str]]:
    rows = conn.execute("SELECT secret_string FROM duckdb_secrets() WHERE type = 's3'").fetchall()
    return [dict(pair.split("=", 1) for pair in row[0].split(";")) for row in rows]


def test_s3_connection_gets_a_secret_scoped_to_the_lake():
    conn = duckdb.connect()

    _s3_backend().configure_duckdb(conn)

    [secret] = _s3_secrets(conn)
    assert secret["scope"] == "s3://lake/dev/"
    assert secret["endpoint"] == "s3.nl-ams.scw.cloud"
    assert secret["url_style"] == "path"
    assert secret["region"] == "nl-ams"
    assert secret["use_ssl"] == "true"
    assert secret["key_id"] == "SCWREADER"


def test_a_quote_in_a_credential_cannot_break_out_of_the_secret_sql():
    conn = duckdb.connect()

    _s3_backend(key_id="a'b", secret="x'); DROP TABLE t; --").configure_duckdb(conn)  # noqa: S106  # injection probe

    [secret] = _s3_secrets(conn)
    assert secret["key_id"] == "a'b"


# Catalog-setup race


class _ScriptedConnection:
    """Stands in for a DuckDB connection whose ``ATTACH`` raises the scripted errors, then succeeds."""

    def __init__(self, *errors: duckdb.Error) -> None:
        self._errors = list(errors)
        self.attaches = 0

    def execute(self, query: str) -> None:
        if query.startswith("ATTACH"):
            self.attaches += 1
            if self._errors:
                raise self._errors.pop(0)


def _attach(conn: _ScriptedConnection) -> None:
    _attach_with_retry(cast("duckdb.DuckDBPyConnection", conn), "ATTACH 'ducklake:...' AS ducklake")


def _init_race_error() -> duckdb.Error:
    """The error a real race raises: Postgres refuses the second CREATE TABLE of the catalog's metadata."""
    return duckdb.Error(
        'Failed to initialize DuckLake: Failed to execute query "CREATE TABLE "public"."ducklake_metadata"(...)": '
        "ERROR:  duplicate key value violates unique constraint ... already exists."
    )


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr("srdp.io.ducklake.time.sleep", slept.append)
    return slept


def test_an_attach_that_loses_the_catalog_setup_race_is_retried(sleeps):
    conn = _ScriptedConnection(_init_race_error())

    _attach(conn)

    assert conn.attaches == 2
    assert sleeps == [1]


def test_the_attach_retry_gives_up_after_three_attempts(sleeps):
    conn = _ScriptedConnection(_init_race_error(), _init_race_error(), _init_race_error())

    with pytest.raises(duckdb.Error, match="already exists"):
        _attach(conn)

    assert conn.attaches == 3
    assert sleeps == [1, 1]


def test_any_other_attach_error_fails_at_once(sleeps):
    conn = _ScriptedConnection(duckdb.IOException("could not connect to server"))

    with pytest.raises(duckdb.IOException):
        _attach(conn)

    assert conn.attaches == 1
    assert sleeps == []


def test_a_settings_error_does_not_print_the_secret():
    """The error lands in startup logs, so it must not echo the key it was given."""
    with pytest.raises(ValidationError) as exc:
        S3StorageSettings(_env_file=None, bucket="lake", secret="do-not-log-me")  # noqa: S106  # leak probe

    assert "do-not-log-me" not in str(exc.value)


# Extensions


class _RecordingConnection:
    """Records the statements it receives and answers the autoinstall setting query."""

    def __init__(self, *, autoinstall: bool) -> None:
        self.autoinstall = autoinstall
        self.statements: list[str] = []
        self.closed = False

    def execute(self, query: str) -> "_RecordingConnection":
        self.statements.append(query)
        return self

    def fetchall(self) -> list[tuple[bool]]:
        return [(self.autoinstall,)]

    def close(self) -> None:
        self.closed = True


def _load_ducklake(conn: _RecordingConnection) -> None:
    load_extension(cast("duckdb.DuckDBPyConnection", conn), "ducklake")


def test_extension_installs_before_load() -> None:
    """A connection that may download extensions (local development) runs INSTALL first."""
    conn = _RecordingConnection(autoinstall=True)

    _load_ducklake(conn)

    assert conn.statements[-2:] == ["INSTALL ducklake", "LOAD ducklake"]


def test_extension_only_loads_offline() -> None:
    """With the extension directory set, nothing is downloaded at start."""
    conn = _RecordingConnection(autoinstall=False)

    _load_ducklake(conn)

    assert conn.statements[-1] == "LOAD ducklake"
    assert "INSTALL ducklake" not in conn.statements


def test_the_extension_directory_turns_downloads_off() -> None:
    """DUCKLAKE_EXTENSION_DIRECTORY points DuckDB at the baked extensions and stops autoinstall."""
    conn = duckdb.connect()

    _configure_extension_directory(conn, _settings(extension_directory="/opt/duckdb/extensions"))

    assert conn.execute("SELECT current_setting('extension_directory')").fetchall()[0][0] == "/opt/duckdb/extensions"
    assert conn.execute("SELECT current_setting('autoinstall_known_extensions')").fetchall()[0][0] is False


def test_no_extension_dir_keeps_downloads() -> None:
    """Local development keeps the default behaviour."""
    conn = duckdb.connect()

    _configure_extension_directory(conn, _settings())

    assert conn.execute("SELECT current_setting('autoinstall_known_extensions')").fetchall()[0][0] is True


# Catalog initialization


def test_a_local_catalog_path_creates_no_directory(tmp_path: Path) -> None:
    """The setup container has no data volume on Kubernetes, so naming the path must not create it."""
    lake = tmp_path / "lake"

    assert catalog_data_path(_settings(data_path=str(lake))) == str(lake.resolve())
    assert not lake.exists()


def test_an_s3_catalog_path_needs_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The path is bucket and prefix, so the setup service needs no storage key to create the catalog."""
    for name, value in (
        ("bucket", "lake"),
        ("prefix", "dev"),
        ("endpoint", "s3.nl-ams.scw.cloud"),
        ("url_style", "path"),
        ("region", "nl-ams"),
    ):
        monkeypatch.setenv(f"DUCKLAKE_S3_{name.upper()}", value)

    assert catalog_data_path(_settings(storage_backend="s3")) == "s3://lake/dev/"


def test_initialize_catalog_attaches_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first attach creates the catalog tables, and the connection closes after it."""
    conn = _RecordingConnection(autoinstall=False)
    monkeypatch.setattr(duckdb, "connect", lambda: conn)

    initialize_catalog(_settings(pg_user="ducklake_writer", pg_db="ducklake", data_path="/data/ducklake"))

    attach = [s for s in conn.statements if s.startswith("ATTACH")]
    assert len(attach) == 1
    assert "user=''ducklake_writer''" in attach[0]
    assert "DATA_PATH '/data/ducklake'" in attach[0]
    assert conn.closed


def test_an_s3_catalog_loads_httpfs(monkeypatch: pytest.MonkeyPatch) -> None:
    """DuckLake checks an s3:// data path at attach, which needs httpfs loaded without autoload."""
    conn = _RecordingConnection(autoinstall=False)
    monkeypatch.setattr(duckdb, "connect", lambda: conn)
    for name, value in (
        ("bucket", "lake"),
        ("endpoint", "s3.nl-ams.scw.cloud"),
        ("url_style", "path"),
        ("region", "nl-ams"),
    ):
        monkeypatch.setenv(f"DUCKLAKE_S3_{name.upper()}", value)

    initialize_catalog(_settings(storage_backend="s3"))

    assert conn.statements.index("LOAD httpfs") < next(
        i for i, s in enumerate(conn.statements) if s.startswith("ATTACH")
    )


def test_password_is_quoted_for_libpq() -> None:
    """A space, quote or backslash in the password stays inside its libpq value."""
    settings = DuckLakeSettings(_env_file=None, pg_password="a b'c\\d")  # noqa: S106  # throwaway test value

    assert "password='a b\\'c\\\\d'" in settings.pg_connection_string


def test_attach_error_masks_the_password(sleeps: list[float]) -> None:
    """DuckDB repeats the connection string in a failed attach, so the password is masked."""
    error = duckdb.IOException("Unable to connect at \"user='u' password='Top\\'Secret'\"")
    conn = cast("duckdb.DuckDBPyConnection", _ScriptedConnection(error))

    with pytest.raises(duckdb.IOException) as raised:
        _attach_with_retry(conn, "ATTACH 'ducklake:...' AS ducklake", secret="Top'Secret")  # noqa: S106  # throwaway test value

    assert "Top" not in str(raised.value)
    assert raised.value.__cause__ is None
