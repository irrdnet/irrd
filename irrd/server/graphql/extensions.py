import logging
import time

from ariadne import format_error
from ariadne.types import Extension
from graphql import GraphQLError

from irrd.server.query_resolver import InvalidQueryException

logger = logging.getLogger(__name__)


class QueryMetadataExtension(Extension):
    """
    Ariadne extension to add query metadata.
    - Returns the execution time
    - Returns SQL queries if SQL trace was enabled
    - Logs the query and execution time
    """

    def __init__(self):
        self.start_timestamp = None
        self.end_timestamp = None

    def request_started(self, context):
        self.start_timestamp = time.perf_counter()

    def format(self, context):
        data = {}
        if self.start_timestamp:
            data["execution"] = time.perf_counter() - self.start_timestamp
        if "sql_queries" in context:
            data["sql_query_count"] = len(context["sql_queries"])
            data["sql_queries"] = context["sql_queries"]

        # Starlette caches the parsed JSON body in the private _json attribute.
        # Ariadne also routes WebSocket connections here, which do not have it.
        request_json = getattr(context["request"], "_json", None)
        if isinstance(request_json, dict) and request_json.get("operationName") != "IntrospectionQuery":
            # Reformat the query to make it fit neatly on a single log line
            query = dict(request_json)
            query["query"] = str(query.get("query", "")).replace(" ", "").replace("\n", " ").replace("\t", "")
            client = context["request"].client.host if context["request"].client else None
            # Truncated, as rejected queries can be of any size
            logger.info(f'{client} ran query in {data.get("execution")}s: {query}'[:5000])
        return data


def error_formatter(error: GraphQLError, debug: bool = False):
    """
    Custom Ariadne error formatter. A generic text is used if the
    server is not in debug mode and the original error is a
    different error (as in, a different kind of exception raised
    during processing). Invalid query errors are caused by the
    client, and are returned to it.
    """
    client_errors = (GraphQLError, InvalidQueryException)
    if debug or not error.original_error or isinstance(error.original_error, client_errors):
        return format_error(error, debug)

    formatted = error.formatted
    formatted["message"] = "Internal server error"
    return formatted
