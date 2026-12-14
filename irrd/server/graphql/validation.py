"""
Limit the number of fragment spreads and fields to prevent a DoS.
Introspection queries from common clients use less than ten fragment
spreads and about 70 fields.
"""

from typing import Collection, List, Optional, Type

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

# Fields are counted as written, so a fragment that is used several times
# is only counted once. Requesting every field of every object class takes
# about 500.
MAX_FIELDS = 2500


class QuerySizeCounter(Visitor):
    fields = 0
    fragment_spreads = 0

    def enter_field(self, *_args) -> None:
        self.fields += 1

    def enter_fragment_spread(self, *_args) -> None:
        self.fragment_spreads += 1


def validate_query(
    schema: GraphQLSchema,
    document_ast: DocumentNode,
    rules: Optional[Collection[Type[ASTValidationRule]]] = None,
    max_errors: Optional[int] = None,
    type_info=None,
) -> List[GraphQLError]:
    counter = QuerySizeCounter()
    visit(document_ast, counter)
    if counter.fragment_spreads > MAX_FRAGMENT_SPREADS:
        return [GraphQLError(f"Query may not have more than {MAX_FRAGMENT_SPREADS} fragment spreads")]
    if counter.fields > MAX_FIELDS:
        return [GraphQLError(f"Query may not have more than {MAX_FIELDS} fields")]
    return validate(schema, document_ast, rules=rules, max_errors=max_errors)
