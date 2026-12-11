"""
GraphQL query validation helpers:
- Limit the number of fragment spreads to prevent a DoS.
  Introspection queries from common clients use less than ten.
- Provide per-request cost validation rules with query variables.
"""

from collections.abc import Collection
from typing import Any

from ariadne.validation import cost_validator
from graphql import (
    ASTValidationRule,
    DocumentNode,
    GraphQLError,
    GraphQLSchema,
    Visitor,
    validate,
    visit,
)

MAX_FRAGMENT_SPREADS = 25

# Bounds the fields one request may ask for, over all its queries, including
# through aliases and fragments. Requesting every field of every object class
# costs about 1100. Introspection fields are not counted.
MAX_GRAPHQL_QUERY_COST = 2500


class FragmentSpreadCounter(Visitor):
    count = 0

    def enter_fragment_spread(self, *_args) -> None:
        self.count += 1


def get_validation_rules(
    context_value: Any | None,
    document: DocumentNode,
    data: dict[str, Any],
) -> list[type[ASTValidationRule]]:
    raw_variables = data.get("variables") if isinstance(data, dict) else None
    variables = raw_variables if isinstance(raw_variables, dict) else {}
    return [
        cost_validator(
            maximum_cost=MAX_GRAPHQL_QUERY_COST,
            default_cost=1,
            variables=variables,
        )
    ]


def validate_query(
    schema: GraphQLSchema,
    document_ast: DocumentNode,
    rules: Collection[type[ASTValidationRule]] | None = None,
    max_errors: int | None = None,
    type_info=None,
) -> list[GraphQLError]:
    counter = FragmentSpreadCounter()
    visit(document_ast, counter)
    if counter.count > MAX_FRAGMENT_SPREADS:
        return [GraphQLError(f"Query may not have more than {MAX_FRAGMENT_SPREADS} fragment spreads")]
    return validate(schema, document_ast, rules=rules, max_errors=max_errors)
