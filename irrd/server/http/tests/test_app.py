from unittest.mock import Mock

import limits.aio.strategies
import limits.storage
import pytest
from starlette.testclient import TestClient

from irrd.server.graphql.validation import MAX_GRAPHQL_QUERY_COST
from irrd.server.query_resolver import QueryResolver
from irrd.storage.database_handler import DatabaseHandler
from irrd.storage.preload import Preloader

from ..app import app, rate_limiter_storage_url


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


@pytest.fixture
def graphql_client(monkeypatch):
    mock_query_resolver = Mock(spec=QueryResolver)
    mock_query_resolver.members_for_set_per_source.return_value = {"EXAMPLE": ["AS65537"]}
    monkeypatch.setattr(
        "irrd.server.graphql.resolvers.QueryResolver",
        lambda preloader, database_handler: mock_query_resolver,
    )
    monkeypatch.setattr(app.state, "preloader", Mock(spec=Preloader), raising=False)
    monkeypatch.setattr(app.state, "database_handler", Mock(spec=DatabaseHandler), raising=False)
    return TestClient(app)


# Required arguments via variables: the bug from issue #1171. The second case
# passes the same values inline, which worked before the fix.
QUERY_VARIABLES = "query asSet($as_set: [String!]!, $sources: [String!]) { recursiveSetMembers(setNames: $as_set, sources: $sources) { rpslPk rootSource members } }"
QUERY_INLINE = 'query { recursiveSetMembers(setNames: ["AS-EXAMPLE"], sources: ["EXAMPLE"]) { rpslPk rootSource members } }'
QUERY_SIMPLE = "query asSet($as_set: [String!]!) { recursiveSetMembers(setNames: $as_set) { members } }"
EXPECTED_DATA = {
    "recursiveSetMembers": [{"rpslPk": "AS-EXAMPLE", "rootSource": "EXAMPLE", "members": ["AS65537"]}]
}


@pytest.mark.parametrize(
    "query,variables",
    [(QUERY_VARIABLES, {"as_set": ["AS-EXAMPLE"], "sources": ["EXAMPLE"]}), (QUERY_INLINE, None)],
)
def test_graphql_required_arguments(graphql_client, query, variables):
    response = graphql_client.post("/graphql/", json={"query": query, "variables": variables})
    assert response.status_code == 200
    assert response.json()["data"] == EXPECTED_DATA
    assert "errors" not in response.json()


@pytest.mark.parametrize(
    "variables,message",
    [
        # No value provided for the required variable.
        (None, "to provide a runtime value"),
        # An explicit null for the required variable.
        ({"as_set": None}, "not to be None"),
    ],
)
def test_graphql_required_variable_value_rejected(graphql_client, variables, message):
    response = graphql_client.post("/graphql/", json={"query": QUERY_SIMPLE, "variables": variables})
    assert response.status_code == 400
    assert "Expected variable '$as_set'" in response.json()["errors"][0]["message"]
    assert message in response.json()["errors"][0]["message"]


def test_graphql_cost_limit_still_enforced(graphql_client):
    fields = " ".join(f"f{i}: members" for i in range(MAX_GRAPHQL_QUERY_COST + 1))
    query = f"query asSet($as_set: [String!]!) {{ recursiveSetMembers(setNames: $as_set) {{ {fields} }} }}"
    response = graphql_client.post(
        "/graphql/", json={"query": query, "variables": {"as_set": ["AS-EXAMPLE"]}}
    )
    assert response.status_code == 400
    assert f"exceeds the maximum cost of {MAX_GRAPHQL_QUERY_COST}" in response.json()["errors"][0]["message"]
