"""The catalog password against a real Postgres: it stays out of DuckDB's errors and attached paths."""

import uuid
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb
import psycopg2
import pytest
from psycopg2 import sql

from srdp.io.ducklake import DuckLakeSettings, setup_ducklake

if TYPE_CHECKING:
    from psycopg2.extensions import connection
    from tests.conftest import Postgres

# A space, a quote and a backslash, which the password must keep on its way to Postgres.
CATALOG_PW = "ca ta'log\\secret-7f3c"
# DuckDB can show the password quoted, so the tests look for this part of it.
PW_MARK = "secret-7f3c"


def _superuser(postgres: "Postgres") -> "connection":
    conn = psycopg2.connect(
        host="127.0.0.1",
        port=postgres.port,
        user="postgres",
        password="pw",  # noqa: S106  # throwaway test value
        dbname="postgres",
    )
    conn.autocommit = True
    return conn


@pytest.fixture
def catalog(postgres: "Postgres", tmp_path: Path) -> DuckLakeSettings:
    """Create a catalog database owned by a new role with ``CATALOG_PW``, and return its settings."""
    name = f"lake_{uuid.uuid4().hex[:8]}"
    with closing(_superuser(postgres)) as pg, pg.cursor() as cur:
        cur.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s").format(sql.Identifier(name)), [CATALOG_PW])
        cur.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(name), sql.Identifier(name)))
    return DuckLakeSettings(
        _env_file=None,
        pg_host="127.0.0.1",
        pg_port=postgres.port,
        pg_user=name,
        pg_password=CATALOG_PW,
        pg_db=name,
        data_path=str(tmp_path / "lake"),
    )


def _block_connections(postgres: "Postgres", database: str) -> None:
    """Refuse new connections to ``database`` and end the open ones, as when the catalog goes down."""
    with closing(_superuser(postgres)) as pg, pg.cursor() as cur:
        cur.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(sql.Identifier(database)))
        cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", [database])


def test_attached_paths_hide_the_password(catalog: DuckLakeSettings) -> None:
    """A SQL user who lists the attached databases does not see the catalog password."""
    conn = setup_ducklake(catalog)

    paths = conn.execute("SELECT path FROM duckdb_databases()").fetchall()

    assert PW_MARK not in str(paths)


def test_lost_catalog_error_hides_password(postgres: "Postgres", catalog: DuckLakeSettings) -> None:
    """A query after the catalog database stops accepting connections fails without the password."""
    conn = setup_ducklake(catalog)
    conn.execute("CREATE TABLE ducklake.main.towns AS SELECT 'Delft' AS name")
    _block_connections(postgres, catalog.pg_db)

    with pytest.raises(duckdb.Error) as raised:
        conn.execute("SELECT name FROM ducklake.main.towns").fetchall()

    assert "Unable to connect to Postgres" in str(raised.value)
    assert PW_MARK not in str(raised.value)


def test_wrong_password_error_hides_it(catalog: DuckLakeSettings) -> None:
    """An attach with a wrong password fails without that password in the error."""
    wrong = catalog.model_copy(update={"pg_password": f"wrong-{CATALOG_PW}"})

    with pytest.raises(duckdb.Error) as raised:
        setup_ducklake(wrong)

    assert "password authentication failed" in str(raised.value)
    assert PW_MARK not in str(raised.value)
