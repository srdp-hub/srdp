import shutil
import subprocess
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import duckdb
import pytest
from dbt.adapters.duckdb.plugins import BasePlugin

DOCKER = shutil.which("docker")
pytestmark = pytest.mark.skipif(DOCKER is None, reason="needs Docker for a throwaway Postgres")


@pytest.fixture
def ducklake_env(monkeypatch, postgres, tmp_path):
    """Point the settings at a fresh catalog database, because a catalog keeps the data path it was created with."""
    database = f"ducklake_{uuid.uuid4().hex[:8]}"
    postgres.createdb(database)
    monkeypatch.setenv("DUCKLAKE_PG_HOST", "127.0.0.1")
    monkeypatch.setenv("DUCKLAKE_PG_PORT", str(postgres.port))
    monkeypatch.setenv("DUCKLAKE_PG_DB", database)
    monkeypatch.setenv("DUCKLAKE_PG_PASSWORD", "pw")
    monkeypatch.setenv("DUCKLAKE_DATA_PATH", str(tmp_path / "lake"))


def test_dbt_connection_gets_the_s3_secret_and_the_attached_lake(monkeypatch, ducklake_env):
    for key, value in {
        "STORAGE_BACKEND": "s3",
        "S3_BUCKET": "lake",
        "S3_PREFIX": "dev",
        "S3_ENDPOINT": "garage:3900",
        "S3_URL_STYLE": "path",
        "S3_REGION": "garage",
        "S3_USE_SSL": "false",
        "S3_KEY_ID": "WRITER",
        "S3_SECRET": "writer-secret",
    }.items():
        monkeypatch.setenv(f"DUCKLAKE_{key}", value)
    plugin = BasePlugin.create("srdp.io.dbt_plugin")
    conn = duckdb.connect()

    plugin.configure_connection(conn)

    [(scope, secret)] = conn.execute("SELECT scope, secret_string FROM duckdb_secrets() WHERE type = 's3'").fetchall()
    assert scope == ["s3://lake/dev/"]
    assert "key_id=WRITER" in secret
    [(data_path,)] = conn.execute("SELECT value FROM ducklake.options() WHERE option_name = 'data_path'").fetchall()
    assert data_path == "s3://lake/dev/"


def test_dbt_connection_on_local_storage_attaches_the_lake_without_a_secret(ducklake_env, tmp_path):
    plugin = BasePlugin.create("srdp.io.dbt_plugin")
    conn = duckdb.connect()

    plugin.configure_connection(conn)

    assert conn.execute("SELECT count(*) FROM duckdb_secrets()").fetchone() == (0,)
    [(data_path,)] = conn.execute("SELECT value FROM ducklake.options() WHERE option_name = 'data_path'").fetchall()
    assert data_path.rstrip("/") == str(tmp_path / "lake")


def test_dbt_connections_racing_to_set_up_a_new_catalog_all_attach(ducklake_env, tmp_path):
    """A dbt run next to Dagster, or a second dbt run, can make the first ATTACH of a new catalog at the same moment."""
    racers = 4
    start = threading.Barrier(racers)
    conns = [duckdb.connect() for _ in range(racers)]

    def attach(conn: duckdb.DuckDBPyConnection) -> None:
        start.wait()
        BasePlugin.create("srdp.io.dbt_plugin").configure_connection(conn)

    with ThreadPoolExecutor(racers) as pool:
        list(pool.map(attach, conns))

    for conn in conns:
        [(data_path,)] = conn.execute("SELECT value FROM ducklake.options() WHERE option_name = 'data_path'").fetchall()
        assert data_path.rstrip("/") == str(tmp_path / "lake")


PROJECT = """
name: twice
version: "1.0.0"
profile: twice
models:
  +database: ducklake
"""
PROFILE = """
twice:
  target: dev
  outputs:
    dev:
      type: duckdb
      path: ":memory:"
      plugins:
        - module: srdp.io.dbt_plugin
"""


@pytest.mark.parametrize("kind", ["view", "table"])
def test_dbt_builds_a_model_twice(ducklake_env, tmp_path, kind):
    """The second build replaces the model of the first, and DuckLake refuses DROP ... CASCADE."""
    project = tmp_path / "project"
    (project / "models").mkdir(parents=True)
    (project / "dbt_project.yml").write_text(PROJECT)
    (project / "profiles.yml").write_text(PROFILE)
    (project / "models" / "numbers.sql").write_text(f"{{{{ config(materialized='{kind}') }}}} select 1 as n")
    # Dagster starts a new dbt process for each run.
    build = [
        sys.executable,
        "-m",
        "dbt.cli.main",
        "build",
        "--project-dir",
        str(project),
        "--profiles-dir",
        str(project),
    ]

    results = [subprocess.run(build, capture_output=True, text=True, check=False) for _ in range(2)]  # noqa: S603

    assert [result.returncode for result in results] == [0, 0], results[-1].stdout
