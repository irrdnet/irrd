from unittest.mock import Mock

import limits.aio.strategies
import limits.storage
import pytest
from starlette.testclient import TestClient

from irrd.server.graphql import resolvers as graphql_resolvers
from irrd.storage.database_handler import DatabaseHandler
from irrd.storage.preload import Preloader

from ..app import app, rate_limiter_storage_url


@pytest.fixture
def graphql_client(monkeypatch):
    monkeypatch.setattr(app.state, "preloader", Mock(spec=Preloader), raising=False)
    monkeypatch.setattr(app.state, "database_handler", Mock(spec=DatabaseHandler), raising=False)
    return TestClient(app)


@pytest.mark.parametrize(
    "redis_url,expected",
    [
        ("redis://localhost", "async+redis://localhost"),
        ("redis://localhost/4", "async+redis://localhost/4"),
        ("redis://localhost:6379", "async+redis://localhost:6379"),
        ("rediss://localhost", "async+rediss://localhost"),
        ("valkey://localhost", "async+valkey://localhost"),
        ("valkeys://localhost", "async+valkeys://localhost"),
        ("unix:///var/run/redis.sock", "async+redis+unix:///var/run/redis.sock"),
    ],
)
def test_rate_limiter_storage_url(redis_url, expected):
    url = rate_limiter_storage_url(redis_url)
    assert url == expected
    # The storage must be an async one, or the HTTP worker fails to start.
    storage = limits.storage.storage_from_string(url, implementation="valkey")
    limits.aio.strategies.MovingWindowRateLimiter(storage)


def test_graphql_database_status_alias(graphql_client, monkeypatch):
    # An alias source carries only source_type and aliased_sources. The other
    # DatabaseStatus fields are nullable, so an alias must not cause a
    # non-null constraint error or null out the whole entry.
    status = {
        "EXAMPLE": {"source_type": "regular", "authoritative": False},
        "EXAMPLE-ALIAS": {"source_type": "alias", "aliased_sources": ["EXAMPLE"]},
    }

    class FakeQueryResolver:
        def __init__(self, preloader, database_handler):
            pass

        def database_status(self, sources=None):
            return status

    monkeypatch.setattr(graphql_resolvers, "QueryResolver", FakeQueryResolver)
    query = "query { databaseStatus { source source_type aliased_sources authoritative } }"
    response = graphql_client.post("/graphql/", json={"query": query})
    assert response.status_code == 200
    assert "errors" not in response.json()
    data = response.json()["data"]["databaseStatus"]
    assert len(data) == 2
    assert {
        "source": "EXAMPLE",
        "source_type": "regular",
        "aliased_sources": None,
        "authoritative": False,
    } in data
    alias = [d for d in data if d["source"] == "EXAMPLE-ALIAS"][0]
    assert alias["source_type"] == "alias"
    assert alias["aliased_sources"] == ["EXAMPLE"]
    assert alias["authoritative"] is None
