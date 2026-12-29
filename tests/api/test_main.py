import anyio
import duckdb
import httpx
import pytest

from srdp.api import main

# Table tNN holds NN + 1 rows. The schemas differ, so a response that holds another request's result does not match.
TABLES = {"alpha": 3, "beta": 40}


def _catalog() -> duckdb.DuckDBPyConnection:
    """Stand in for the DuckLake catalog with an in-memory database attached as ``ducklake``."""
    conn = duckdb.connect()
    conn.execute("ATTACH ':memory:' AS ducklake")
    for schema, count in TABLES.items():
        conn.execute(f"CREATE SCHEMA ducklake.{schema}")
        for i in range(count):
            conn.execute(f"CREATE TABLE ducklake.{schema}.t{i:02d} AS SELECT range AS x FROM range({i + 1})")
    return conn


@pytest.fixture
def setup_calls(monkeypatch):
    """Make the API open the stand-in catalog, and record each connection it opens."""
    calls: list[duckdb.DuckDBPyConnection] = []

    def setup_ducklake() -> duckdb.DuckDBPyConnection:
        calls.append(_catalog())
        return calls[-1]

    monkeypatch.setattr(main, "setup_ducklake", setup_ducklake)
    monkeypatch.setattr(main, "_conn", None)
    yield calls
    for conn in calls:
        conn.close()


def _get_all(requests: list[tuple[str, dict]]) -> list[httpx.Response]:
    """Send every request to the API at the same time, as concurrent clients do.

    FastAPI runs each sync handler on a worker thread, so the handlers run in parallel.
    """
    responses: dict[int, httpx.Response] = {}

    async def run() -> None:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:

            async def get(i: int, path: str, params: dict) -> None:
                responses[i] = await client.get(path, params=params)

            async with anyio.create_task_group() as tg:
                for i, (path, params) in enumerate(requests):
                    tg.start_soon(get, i, path, params)

    anyio.run(run)
    return [responses[i] for i in range(len(requests))]


def _cases() -> list[tuple[str, dict, dict]]:
    """Return requests with the response each must get: a table list, a table's info and its preview."""
    cases = []
    for schema, count in TABLES.items():
        names = [f"t{i:02d}" for i in range(count)]
        last = names[-1]
        cases += [
            (
                "/catalog/tables",
                {"schema": schema},
                {"tables": [{"schema": schema, "table": name} for name in names]},
            ),
            (
                f"/catalog/tables/{schema}/{last}",
                {},
                {"schema": schema, "table": last, "row_count": count, "columns": [{"name": "x", "type": "BIGINT"}]},
            ),
            (
                f"/catalog/tables/{schema}/{last}/preview",
                {"limit": 100},
                {"schema": schema, "table": last, "rows": [{"x": x} for x in range(count)]},
            ),
        ]
    return cases


def test_concurrent_requests_get_own_results(setup_calls):
    """300 requests at the same time for two schemas each get the response of their own request."""
    cases = _cases() * 50
    responses = _get_all([(path, params) for path, params, _ in cases])

    wrong = [
        f"{path} {params}: {response.status_code} {response.text[:200]}"
        for (path, params, expected), response in zip(cases, responses, strict=True)
        if response.status_code != httpx.codes.OK or response.json() != expected
    ]
    assert not wrong, f"{len(wrong)} of {len(cases)} responses wrong or failed, first: {wrong[0]}"


def test_one_request_at_a_time_gets_its_result(setup_calls):
    """Table list, info and preview of an existing table each return 200 and the expected result."""
    for path, params, expected in _cases():
        response = _get_all([(path, params)])[0]

        assert response.status_code == httpx.codes.OK, f"{path}: {response.status_code} {response.text[:200]}"
        assert response.json() == expected


def test_missing_table_returns_404(setup_calls):
    """Info and preview of a table that does not exist, one after the other, return the catalog's 404."""
    for path in ["/catalog/tables/alpha/nope", "/catalog/tables/alpha/nope/preview"]:
        response = _get_all([(path, {})])[0]

        assert response.status_code == httpx.codes.NOT_FOUND, path
        assert response.json() == {"detail": "Table alpha.nope not found"}


def test_cold_burst_opens_one_catalog_connection(setup_calls):
    """30 requests at the same time on an API without a connection open the catalog connection once."""
    responses = _get_all([("/catalog/schemas", {})] * 30)

    assert [response.status_code for response in responses] == [httpx.codes.OK] * 30
    assert len(setup_calls) == 1


def test_requests_share_one_catalog_connection(setup_calls):
    """Two requests one after the other open the catalog connection once."""
    first, second = (_get_all([request])[0] for request in [("/catalog/schemas", {}), ("/catalog/tables", {})])

    assert first.json()["schemas"] == ["alpha", "beta", "main"]
    assert len(second.json()["tables"]) == sum(TABLES.values())
    assert len(setup_calls) == 1
