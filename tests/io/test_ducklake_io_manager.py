import duckdb
import polars as pl
import pytest
from dagster import AssetKey, StaticPartitionsDefinition, asset, build_output_context, materialize

from srdp.io.ducklake import DuckLakeIOManager, asset_key_path_to_table_ref


@pytest.fixture
def lake(tmp_path):
    conn = duckdb.connect()
    conn.execute("INSTALL ducklake")
    conn.execute("LOAD ducklake")
    conn.execute(f"ATTACH 'ducklake:{tmp_path}/catalog.duckdb' AS ducklake (DATA_PATH '{tmp_path}/data')")
    yield conn
    conn.close()


def _write(conn: duckdb.DuckDBPyConnection, key: list[str], frame: pl.DataFrame | pl.LazyFrame) -> None:
    DuckLakeIOManager(conn).handle_output(build_output_context(asset_key=AssetKey(key)), frame)


def test_partitioned_asset_is_refused(lake):
    @asset(key=["raw", "orders"], partitions_def=StaticPartitionsDefinition(["2025", "2026"]))
    def orders() -> pl.DataFrame:
        return pl.DataFrame({"year": ["2025"]})

    with pytest.raises(NotImplementedError, match="is partitioned"):
        materialize([orders], partition_key="2025", resources={"io_manager": DuckLakeIOManager(lake)})


def test_two_assets_cannot_share_a_table(lake):
    _write(lake, ["raw", "eu", "orders"], pl.DataFrame({"src": ["first"]}))

    with pytest.raises(ValueError, match="belongs to asset raw/eu/orders"):
        _write(lake, ["raw", "eu_orders"], pl.DataFrame({"src": ["second"]}))

    assert lake.sql("SELECT src FROM ducklake.raw.eu_orders").fetchall() == [("first",)]


def test_a_refused_write_does_not_block_the_next(lake):
    _write(lake, ["raw", "eu", "orders"], pl.DataFrame({"v": [1]}))
    with pytest.raises(ValueError, match="belongs to asset"):
        _write(lake, ["raw", "eu_orders"], pl.DataFrame({"v": [2]}))

    _write(lake, ["raw", "eu", "orders"], pl.DataFrame({"v": [3]}))

    assert lake.sql("SELECT v FROM ducklake.raw.eu_orders").fetchall() == [(3,)]


@pytest.mark.parametrize("key", [["raw", "Orders"], ["RAW", "orders"]])
def test_table_owner_ignores_upper_case(lake, key):
    """DuckDB sees raw.Orders, RAW.orders and raw.orders as the same table."""
    _write(lake, ["raw", "orders"], pl.DataFrame({"src": ["first"]}))

    with pytest.raises(ValueError, match="belongs to asset raw/orders"):
        _write(lake, key, pl.DataFrame({"src": ["second"]}))

    assert lake.sql("SELECT src FROM ducklake.raw.orders").fetchall() == [("first",)]


def test_owner_check_is_in_the_transaction(lake, monkeypatch):
    """A table that another writer commits after the owner check is not replaced."""
    check = DuckLakeIOManager._require_same_owner
    other = lake.cursor()

    def commit_in_between(self, path, owner):
        check(self, path, owner)
        monkeypatch.setattr(DuckLakeIOManager, "_require_same_owner", check)
        _write(other, ["raw", "eu", "orders"], pl.DataFrame({"src": ["first"]}))

    monkeypatch.setattr(DuckLakeIOManager, "_require_same_owner", commit_in_between)
    with pytest.raises(duckdb.Error):
        _write(lake, ["raw", "eu_orders"], pl.DataFrame({"src": ["second"]}))

    assert lake.sql("SELECT src FROM ducklake.raw.eu_orders").fetchall() == [("first",)]


def test_an_asset_replaces_its_own_table(lake):
    _write(lake, ["raw", "orders"], pl.DataFrame({"v": [1]}))
    _write(lake, ["raw", "orders"], pl.DataFrame({"v": [2]}))

    assert lake.sql("SELECT v FROM ducklake.raw.orders").fetchall() == [(2,)]


def test_a_table_without_an_owner_is_adopted(lake):
    """Tables from a release before the owner was recorded have no comment."""
    lake.execute("CREATE SCHEMA ducklake.raw")
    lake.execute("CREATE TABLE ducklake.raw.orders AS SELECT 1 AS v")

    _write(lake, ["raw", "orders"], pl.DataFrame({"v": [2]}))

    assert lake.sql("SELECT v FROM ducklake.raw.orders").fetchall() == [(2,)]
    with pytest.raises(ValueError, match="belongs to asset raw/orders"):
        _write(lake, ["raw", "Orders"], pl.DataFrame({"v": [3]}))


@pytest.mark.parametrize(
    ("key", "table"),
    [
        (["my-raw", "orders"], '"my-raw".orders'),
        (["raw", "2024_orders"], 'raw."2024_orders"'),
        (["orders"], "main.orders"),
    ],
)
def test_names_that_need_quotes_work(lake, key, table):
    _write(lake, key, pl.DataFrame({"v": [1]}))

    assert lake.sql(f"SELECT v FROM ducklake.{table}").fetchall() == [(1,)]


def test_a_failed_write_keeps_the_old_table(lake):
    _write(lake, ["raw", "orders"], pl.DataFrame({"v": ["1"]}))
    failing = pl.LazyFrame({"v": ["x"]}).select(pl.col("v").cast(pl.Int64))

    with pytest.raises(Exception, match="conversion"):
        _write(lake, ["raw", "orders"], failing)

    assert lake.sql("SELECT v FROM ducklake.raw.orders").fetchall() == [("1",)]


@pytest.mark.parametrize(
    ("key", "table"),
    [
        (["orders"], "ducklake.main.orders"),
        (["raw", "orders"], "ducklake.raw.orders"),
        (["raw", "eu", "orders"], "ducklake.raw.eu_orders"),
    ],
)
def test_asset_key_gives_table_name(key: list[str], table: str) -> None:
    """The IO manager and the lineage bridge share this rule, so a change breaks both."""
    assert asset_key_path_to_table_ref(key) == table
