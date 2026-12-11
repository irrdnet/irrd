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


def test_graphql_required_arguments_via_variables(monkeypatch, config_override):
    config_override({"sources": {"EXAMPLE": {}}})
    mock_query_resolver = Mock(spec=QueryResolver)
    mock_query_resolver.members_for_set_per_source.return_value = {"EXAMPLE": ["AS65537"]}
    mock_query_resolver.routes_for_as_set.return_value = ["192.0.2.0/24"]
    mock_query_resolver.routes_for_origin.return_value = ["2001:db8::/48"]
    monkeypatch.setattr(
        "irrd.server.graphql.resolvers.QueryResolver",
        lambda preloader, database_handler: mock_query_resolver,
    )
    monkeypatch.setattr(app.state, "preloader", Mock(spec=Preloader), raising=False)
    monkeypatch.setattr(app.state, "database_handler", Mock(spec=DatabaseHandler), raising=False)

    client = TestClient(app)

    response = client.post(
        "/graphql/",
        json={
            "query": (
                """
                query asSet($as_set: [String!]!, $sources: [String!]) {
                    recursiveSetMembers(setNames: $as_set, sources: $sources) {
                        rpslPk
                        rootSource
                        members
                    }
                }
            """
            ),
            "variables": {"as_set": ["AS-EXAMPLE"], "sources": ["EXAMPLE"]},
        },
    )
    assert response.status_code == 200
    assert response.json()["data"] == {
        "recursiveSetMembers": [{"rpslPk": "AS-EXAMPLE", "rootSource": "EXAMPLE", "members": ["AS65537"]}]
    }
    assert "errors" not in response.json()

    response = client.post(
        "/graphql/",
        json={
            "query": (
                """
                query asSetPrefixes($as_set: [String!]!) {
                    asSetPrefixes(setNames: $as_set) {
                        rpslPk
                        prefixes
                    }
                }
            """
            ),
            "variables": {"as_set": ["AS-EXAMPLE"]},
        },
    )
    assert response.status_code == 200
    assert response.json()["data"] == {
        "asSetPrefixes": [{"rpslPk": "AS-EXAMPLE", "prefixes": ["192.0.2.0/24"]}]
    }

    response = client.post(
        "/graphql/",
        json={
            "query": (
                """
                query asnPrefixes($asns: [ASN!]!) {
                    asnPrefixes(asns: $asns) {
                        asn
                        prefixes
                    }
                }
            """
            ),
            "variables": {"asns": [65537]},
        },
    )
    assert response.status_code == 200
    assert response.json()["data"] == {"asnPrefixes": [{"asn": 65537, "prefixes": ["2001:db8::/48"]}]}

    response = client.post(
        "/graphql/",
        json={
            "query": (
                """
                query asSet($as_set: [String!]!) {
                    recursiveSetMembers(setNames: $as_set) {
                        members
                    }
                }
            """
            ),
        },
    )
    assert response.status_code == 400
    assert "Expected variable '$as_set'" in response.json()["errors"][0]["message"]

    fields = " ".join(f"f{i}: members" for i in range(MAX_GRAPHQL_QUERY_COST + 1))
    response = client.post(
        "/graphql/",
        json={
            "query": (
                f"""
                query asSet($as_set: [String!]!) {{
                    recursiveSetMembers(setNames: $as_set) {{
                        {fields}
                    }}
                }}
            """
            ),
            "variables": {"as_set": ["AS-EXAMPLE"]},
        },
    )
    assert response.status_code == 400
    assert f"exceeds the maximum cost of {MAX_GRAPHQL_QUERY_COST}" in response.json()["errors"][0]["message"]
