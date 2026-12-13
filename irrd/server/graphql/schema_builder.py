from ariadne import make_executable_schema
from asgiref.sync import sync_to_async as sta
from graphql import GraphQLError
from IPy import IP

from ...utils.text import clean_ip_value_error
from .resolvers import (
    resolve_as_set_prefixes,
    resolve_asn_prefixes,
    resolve_database_status,
    resolve_recursive_set_members,
    resolve_rpsl_object_adminc_objs,
    resolve_rpsl_object_journal,
    resolve_rpsl_object_member_of_objs,
    resolve_rpsl_object_members_by_ref_objs,
    resolve_rpsl_object_members_objs,
    resolve_rpsl_object_mnt_by_objs,
    resolve_rpsl_object_techc_objs,
    resolve_rpsl_object_type,
    resolve_rpsl_objects,
)
from .schema_generator import SchemaGenerator


def _offload(func):
    """
    Run a generator resolver in a worker thread. sync_to_async() alone returns
    the generator unexecuted, so its body (the database queries) would run on
    the event loop thread; materialising the results here runs them in the
    worker. thread_sensitive=True serialises the calls, as the shared
    DatabaseHandler connection is not safe for concurrent use.
    """

    @sta(thread_sensitive=True)
    def wrapper(*args, **kwargs):
        return list(func(*args, **kwargs))

    return wrapper


def build_executable_schema():
    """
    Build an executable schema.
    This takes the schema from the schema generator, and attaches
    the resolvers for each field. It also sets up custom parsing
    for IP and ASN input fields.
    """
    schema = SchemaGenerator()

    schema.rpsl_object_type.set_type_resolver(sta(resolve_rpsl_object_type, thread_sensitive=False))
    schema.rpsl_contact_union_type.set_type_resolver(sta(resolve_rpsl_object_type, thread_sensitive=False))

    schema.query_type.set_field("rpslObjects", _offload(resolve_rpsl_objects))
    schema.query_type.set_field("databaseStatus", _offload(resolve_database_status))
    schema.query_type.set_field("asnPrefixes", _offload(resolve_asn_prefixes))
    schema.query_type.set_field("asSetPrefixes", _offload(resolve_as_set_prefixes))
    schema.query_type.set_field("recursiveSetMembers", _offload(resolve_recursive_set_members))

    schema.rpsl_object_type.set_field("mntByObjs", _offload(resolve_rpsl_object_mnt_by_objs))
    schema.rpsl_object_type.set_field("journal", _offload(resolve_rpsl_object_journal))
    for object_type in schema.object_types:
        if "adminCObjs" in schema.graphql_types[object_type.name]:
            object_type.set_field("adminCObjs", _offload(resolve_rpsl_object_adminc_objs))
    for object_type in schema.object_types:
        if "techCObjs" in schema.graphql_types[object_type.name]:
            object_type.set_field("techCObjs", _offload(resolve_rpsl_object_techc_objs))
    for object_type in schema.object_types:
        if "mbrsByRefObjs" in schema.graphql_types[object_type.name]:
            object_type.set_field("mbrsByRefObjs", _offload(resolve_rpsl_object_members_by_ref_objs))
    for object_type in schema.object_types:
        if "memberOfObjs" in schema.graphql_types[object_type.name]:
            object_type.set_field("memberOfObjs", _offload(resolve_rpsl_object_member_of_objs))
    for object_type in schema.object_types:
        if "membersObjs" in schema.graphql_types[object_type.name]:
            object_type.set_field("membersObjs", _offload(resolve_rpsl_object_members_objs))

    @schema.asn_scalar_type.value_parser
    def parse_asn_scalar(value):
        try:
            return int(value)
        except ValueError:
            raise GraphQLError(f"Invalid ASN: {value}; must be numeric")

    @schema.ip_scalar_type.value_parser
    def parse_ip_scalar(value):
        try:
            return IP(value)
        except ValueError as ve:
            raise GraphQLError(f"Invalid IP: {value}: {clean_ip_value_error(ve)}")

    return make_executable_schema(schema.type_defs, *schema.object_types)
