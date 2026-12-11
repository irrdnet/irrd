from graphql import build_schema, get_introspection_query, parse, specified_rules

from ..validation import (
    MAX_FRAGMENT_SPREADS,
    MAX_GRAPHQL_QUERY_COST,
    get_validation_rules,
    validate_query,
)

SCHEMA = build_schema("""
    type Query {
        name: String
        items(names: [String!]!, optional: [String!]): [String]
    }
    """)
RULES = list(specified_rules)


def test_excessive_fragment_spreads_refused():
    query = "{ name %s }\nfragment F on Query { name }" % ("...F " * (MAX_FRAGMENT_SPREADS + 1))
    errors = validate_query(SCHEMA, parse(query), rules=RULES)
    assert [error.message for error in errors] == [
        f"Query may not have more than {MAX_FRAGMENT_SPREADS} fragment spreads"
    ]


def test_valid_queries_accepted():
    for query in ["{ name }", get_introspection_query()]:
        assert not validate_query(SCHEMA, parse(query), rules=RULES)


def test_other_validation_rules_are_kept():
    assert validate_query(SCHEMA, parse("{ nonexistent }"), rules=RULES)


def test_get_validation_rules_with_required_variable():
    query = """
    query getItems($names: [String!]!, $optional: [String!]) {
        items(names: $names, optional: $optional)
    }
    """
    document = parse(query)

    for variables in (
        {"names": ["AS-EXAMPLE"]},
        {"names": ["AS-EXAMPLE"], "optional": ["TEST1"]},
        {"names": ["AS-EXAMPLE"], "optional": None},
    ):
        rules = RULES + list(get_validation_rules(None, document, {"variables": variables}))
        assert not validate_query(SCHEMA, document, rules=rules)

    for data in (
        {"variables": {}},
        {"variables": None},
        {},
        {"variables": "not-a-dict"},
        None,
    ):
        rules = RULES + list(get_validation_rules(None, document, data))  # type: ignore[arg-type]
        errors = validate_query(SCHEMA, document, rules=rules)
        assert len(errors) == 1
        assert "Expected variable '$names' provided to type '[String!]!' to provide a runtime value." in (
            errors[0].message
        )

    rules = RULES + list(get_validation_rules(None, document, {"variables": {"names": None}}))
    errors = validate_query(SCHEMA, document, rules=rules)
    assert len(errors) == 1
    assert "Expected variable '$names' provided to non-null type '[String!]!' not to be None." in (
        errors[0].message
    )


def test_get_validation_rules_enforces_max_cost():
    fields = " ".join(f"f{i}: name" for i in range(MAX_GRAPHQL_QUERY_COST + 1))
    document = parse(f"{{ {fields} }}")
    rules = RULES + list(get_validation_rules(None, document, {}))
    errors = validate_query(SCHEMA, document, rules=rules)
    assert len(errors) == 1
    assert f"exceeds the maximum cost of {MAX_GRAPHQL_QUERY_COST}" in errors[0].message
