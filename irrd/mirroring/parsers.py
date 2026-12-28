import logging
import re

from irrd.conf import get_object_class_filter_for_source, get_setting
from irrd.rpki.validators import BulkRouteROAValidator
from irrd.rpsl.parser import RPSLObject, UnknownRPSLObjectClassException
from irrd.rpsl.rpsl_objects import RPSLKeyCert, rpsl_object_from_text
from irrd.scopefilter.validators import ScopeFilterValidator
from irrd.storage.database_handler import DatabaseHandler
from irrd.storage.models import DatabaseOperation, JournalEntryOrigin
from irrd.utils.text import remove_last_modified, split_paragraphs_rpsl, splitline_unicodesafe

from ..storage.queries import RPSLDatabaseQuery
from .nrtm_operation import NRTMOperation

logger = logging.getLogger(__name__)
nrtm_start_line_re = re.compile(
    (
        r"^% *START *Version: *(?P<version>\d+) +(?P<source>[\w-]+)"
        r" +(?P<first_serial>\d+)-(?P<last_serial>\d+)( FILTERED)?\n$"
    ),
    flags=re.MULTILINE,
)
nrtm_error_line_re = re.compile(r"^%+ *ERROR", flags=re.IGNORECASE)


class RPSLImportError(Exception):
    def __init__(self, message: str) -> None:
        self.message = message


class MirrorFileImportParserBase:
    """
    This parser handles parsing of objects into an RPSLObject,
    applying filters like ROA, scope filter, and keeping counts.
    It is used by all bulk importers.

    If direct_error_return is set, run_import() immediately returns
    upon an encountering an error message. It will return an error
    string.
    """

    obj_parsed = 0  # Total objects found
    obj_errors = 0  # Objects with errors
    obj_ignored_class = 0  # Objects ignored due to object_class_filter setting
    obj_unknown = 0  # Objects with unknown classes
    unknown_object_classes: set[str] = set()  # Set of encountered unknown classes

    def __init__(
        self,
        source: str,
        filename: str,
        database_handler: DatabaseHandler,
        direct_error_return: bool = False,
        roa_validator: BulkRouteROAValidator | None = None,
    ) -> None:
        self.source = source
        self.filename = filename
        self.database_handler = database_handler
        self.direct_error_return = direct_error_return
        self.roa_validator = roa_validator
        self.obj_parsed = 0  # Total objects found
        self.obj_errors = 0  # Objects with errors
        self.obj_ignored_class = 0  # Objects ignored due to object_class_filter setting
        self.obj_unknown = 0  # Objects with unknown classes
        self.unknown_object_classes: set[str] = set()  # Set of encountered unknown classes
        self.scopefilter_validator = ScopeFilterValidator()
        self.strict_validation_key_cert = get_setting(
            f"sources.{self.source}.strict_import_keycert_objects", False
        )
        self.object_class_filter = get_object_class_filter_for_source(source)
        super().__init__()

    def parse_object(self, rpsl_text: str) -> RPSLObject | None:
        """
        Parse and validate a single object and return it.
        If there is a parsing error, unknown object class, invalid source:
        - if direct_error_return is set, raises an RPSLImportError
        - otherwise, returns None
        """
        try:
            self.obj_parsed += 1
            # If an object turns out to be a key-cert, and strict_import_keycert_objects
            # is set, parse it again with strict validation to load it in the GPG keychain.
            obj = rpsl_object_from_text(rpsl_text.strip(), strict_validation=False)
            if self.strict_validation_key_cert and obj.__class__ == RPSLKeyCert:
                obj = rpsl_object_from_text(rpsl_text.strip(), strict_validation=True)

            if obj.messages.errors():
                log_msg = (
                    f"Parsing errors: {obj.messages.errors()}, original object text follows:\n{rpsl_text}"
                )
                if self.direct_error_return:
                    raise RPSLImportError(log_msg)
                self.database_handler.record_mirror_error(self.source, log_msg)
                logger.critical(
                    f"Parsing errors occurred while importing from file for {self.source}. "
                    "This object is ignored, causing potential data inconsistencies. A new operation for "
                    "this update, without errors, will still be processed and cause the inconsistency to "
                    f"be resolved. Parser error messages: {obj.messages.errors()}; "
                    f"original object text follows:\n{rpsl_text}"
                )
                self.obj_errors += 1
                return None

            if obj.source() != self.source:
                msg = f"Invalid source {obj.source()} for object {obj.pk()}, expected {self.source}"
                if self.direct_error_return:
                    raise RPSLImportError(msg)
                logger.critical(msg + ". This object is ignored, causing potential data inconsistencies.")
                self.database_handler.record_mirror_error(self.source, msg)
                self.obj_errors += 1
                return None

            if self.object_class_filter and obj.rpsl_object_class.lower() not in self.object_class_filter:
                self.obj_ignored_class += 1
                return None

            if self.roa_validator and obj.is_route and obj.prefix_length and obj.asn_first:
                obj.rpki_status = self.roa_validator.validate_route(
                    str(obj.ip_first), obj.prefix_length, obj.asn_first, obj.source()
                )

            obj.scopefilter_status, _ = self.scopefilter_validator.validate_rpsl_object(obj)

            return obj

        except UnknownRPSLObjectClassException as e:
            # Ignore legacy IRRd artifacts
            # https://github.com/irrdnet/irrd4/issues/232
            if e.rpsl_object_class.startswith("*xx"):
                self.obj_parsed -= 1  # This object does not exist to us
                return None
            if self.direct_error_return:
                raise RPSLImportError(f"Unknown object class: {e.rpsl_object_class}")
            self.obj_unknown += 1
            self.unknown_object_classes.add(e.rpsl_object_class)
        return None

    def log_report_with_prefix(self, prefix: str) -> None:
        obj_successful = self.obj_parsed - self.obj_unknown - self.obj_errors - self.obj_ignored_class
        logger.info(
            f"{prefix}: {self.obj_parsed} objects read, "
            f"{obj_successful} objects inserted, "
            f"ignored {self.obj_errors} due to errors, "
            f"ignored {self.obj_ignored_class} due to object_class_filter"
        )
        self.log_unknown_object_classes()

    def log_unknown_object_classes(self):
        if self.obj_unknown:
            unknown_formatted = ", ".join(self.unknown_object_classes)
            logger.warning(
                f"Ignored {self.obj_unknown} objects found in import for {self.source} due to unknown "
                f"object classes: {unknown_formatted}"
            )


class MirrorFileImportParser(MirrorFileImportParserBase):
    """
    This parser handles imports of files for mirror databases.
    Note that this parser can be called multiple times for a single
    full import, as some databases use split files.

    If direct_error_return is set, run_import() immediately returns
    upon an encountering an error message. It will return an error
    string.
    """

    def __init__(self, serial: int | None = None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.serial = serial
        logger.debug(f"Starting file import of {self.source} from {self.filename}")

    def run_import(self) -> str | None:
        """
        Run the actual import. If direct_error_return is set, returns an error
        string on encountering the first error. Otherwise, returns None.
        """
        f = open(self.filename, encoding="utf-8", errors="backslashreplace")
        for paragraph in split_paragraphs_rpsl(f):
            try:
                rpsl_obj = self.parse_object(paragraph)
            except RPSLImportError as e:
                if self.direct_error_return:
                    return e.message
            else:
                if rpsl_obj:
                    self.database_handler.upsert_rpsl_object(rpsl_obj, origin=JournalEntryOrigin.mirror)

        self.log_report()
        f.close()
        if self.serial:
            self.database_handler.record_serial_seen(self.source, self.serial)

        return None

    def log_report(self) -> None:
        self.log_report_with_prefix(f"File import for {self.source}")


class MirrorUpdateFileImportParser(MirrorFileImportParserBase):
    """
    This parser handles files for mirror databases, and processes them
    as the new state of that mirror, including journal entries if needed.
    Note that this parser *can not* be called multiple times for a single
    full import, i.e. it is not compatible with split files - when given
    a particular file, that is treated as the full current state of that
    particular source.

    If direct_error_return is set, run_import() immediately returns
    upon an encountering an error message. It will return an error
    string.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        logger.debug(f"Starting update import for {self.source} from {self.filename}")
        self.obj_new = 0  # New objects
        self.obj_modified = 0  # Modified objects
        self.obj_retained = 0  # Retained and possibly modified objects
        self.obj_deleted = 0  # Deleted objects

    def run_import(self) -> str | None:
        """
        Run the actual import. If direct_error_return is set, returns an error
        string on encountering the first error. Otherwise, returns None.
        """
        objs_from_file = []
        f = open(self.filename, encoding="utf-8", errors="backslashreplace")
        for paragraph in split_paragraphs_rpsl(f):
            try:
                rpsl_obj = self.parse_object(paragraph)
            except RPSLImportError as e:
                if self.direct_error_return:
                    return e.message
            else:
                if rpsl_obj:
                    objs_from_file.append(rpsl_obj)
        f.close()

        query = RPSLDatabaseQuery(
            ordered_by_sources=False, enable_ordering=False, column_names=["rpsl_pk", "object_class"]
        ).sources([self.source])
        current_pks = {
            (row["rpsl_pk"], row["object_class"]) for row in self.database_handler.execute_query(query)
        }

        file_objs_by_pk = {(obj.pk(), obj.rpsl_object_class): obj for obj in objs_from_file}
        file_pks = set(file_objs_by_pk.keys())
        new_pks = file_pks - current_pks
        deleted_pks = current_pks - file_pks
        retained_pks = file_pks.intersection(current_pks)

        self.obj_new = len(new_pks)
        self.obj_deleted = len(deleted_pks)
        self.obj_retained = len(retained_pks)

        for (rpsl_pk, object_class), file_obj in filter(lambda i: i[0] in new_pks, file_objs_by_pk.items()):
            self.database_handler.upsert_rpsl_object(file_obj, JournalEntryOrigin.synthetic_nrtm)

        for rpsl_pk, object_class in deleted_pks:
            self.database_handler.delete_rpsl_object(
                rpsl_pk=rpsl_pk,
                source=self.source,
                object_class=object_class,
                origin=JournalEntryOrigin.synthetic_nrtm,
            )

        # This query does not filter on retained_pks. The expectation is that most
        # objects are retained, and therefore it is much faster to query the entire source.
        query = RPSLDatabaseQuery(
            ordered_by_sources=False,
            enable_ordering=False,
            column_names=["rpsl_pk", "object_class", "object_text"],
        )
        query = query.sources([self.source])
        for row in self.database_handler.execute_query(query):
            try:
                file_obj = file_objs_by_pk[(row["rpsl_pk"], row["object_class"])]
            except KeyError:
                continue
            if file_obj.render_rpsl_text() != remove_last_modified(row["object_text"]):
                self.database_handler.upsert_rpsl_object(file_obj, JournalEntryOrigin.synthetic_nrtm)
                self.obj_modified += 1

        self.log_report()
        return None

    def log_report(self) -> None:
        obj_successful = self.obj_parsed - self.obj_unknown - self.obj_errors - self.obj_ignored_class
        logger.info(
            f"File update for {self.source}: {self.obj_parsed} objects read, "
            f"{obj_successful} objects processed, "
            f"{self.obj_new} objects newly inserted, "
            f"{self.obj_deleted} objects newly deleted, "
            f"{self.obj_retained} objects retained, of which "
            f"{self.obj_modified} modified, "
            f"ignored {self.obj_errors} due to errors, "
            f"ignored {self.obj_ignored_class} due to object_class_filter, "
            f"source {self.filename}"
        )
        self.log_unknown_object_classes()


class NRTMStreamParser:
    """
    The NRTM parser takes the data of an NRTM string, and splits it
    into individual operations, matched with their serial and
    whether they are an ADD/DEL operation.

    Creating an instance will fill the attributes:
    - first_serial: the first serial found in the data
    - last_serial: the last serial found
    - nrtm_source: the RPSL source recorded in the START header (must be equal to expected source)
    - operations: a list of NRTMOperation objects

    Raises a ValueError for invalid NRTM data.
    """

    first_serial = -1
    last_serial = -1
    nrtm_source: str | None = None
    _current_op_serial = -1

    def __init__(self, source: str, nrtm_data: str, database_handler: DatabaseHandler) -> None:
        self.source = source
        self.database_handler = database_handler
        self.rpki_aware = bool(get_setting("rpki.roa_source"))
        self.strict_validation_key_cert = get_setting(
            f"sources.{self.source}.strict_import_keycert_objects", False
        )
        self.object_class_filter = get_object_class_filter_for_source(source)
        super().__init__()
        self.operations: list[NRTMOperation] = []
        self._split_stream(nrtm_data)

    def _split_stream(self, data: str) -> None:
        """Split a stream into individual operations."""
        if self._handle_possible_error_response(data):
            return

        paragraphs = split_paragraphs_rpsl(data, strip_comments=False)
        last_comment_seen = ""

        for paragraph in paragraphs:
            if self._handle_possible_start_line(paragraph):
                continue
            elif paragraph.startswith(("%", "#")):
                last_comment_seen = paragraph
            elif paragraph.startswith(("ADD", "DEL")):
                self._handle_operation(paragraph, paragraphs)

        if self.nrtm_source and last_comment_seen.upper().strip() != f"%END {self.source}":
            msg = (
                f"NRTM stream error for {self.source}: last comment paragraph expected to be "
                f'"%END {self.source}", but is actually "{last_comment_seen.upper().strip()}" - '
                "could be caused by TCP disconnection during NRTM query or mirror server "
                "returning an error or an otherwise incomplete or invalid response"
            )
            logger.error(msg)
            self.database_handler.record_mirror_error(self.source, msg)
            raise ValueError(msg)

        if self._current_op_serial > self.last_serial and self.version != "3":
            msg = (
                f"NRTM stream error for {self.source}: expected operations up to and including serial "
                f"{self.last_serial}, last operation was {self._current_op_serial}"
            )
            logger.error(msg)
            self.database_handler.record_mirror_error(self.source, msg)
            raise ValueError(msg)

        if self.last_serial > 0:
            self.database_handler.record_serial_newest_mirror(self.source, self.last_serial)

    def _handle_possible_error_response(self, data: str) -> bool:
        """
        Check whether the mirror server rejected the query, and if so, record this.

        Such a response has an error comment, and no START line. An error after a
        START line is an incomplete stream, which is handled in _split_stream().
        This does not raise an exception, as there are no operations to discard.
        """
        errors = []
        for line in splitline_unicodesafe(data):
            if nrtm_start_line_re.match(f"{line}\n"):
                return False
            if nrtm_error_line_re.match(line):
                errors.append(line.strip())
        if not errors:
            return False

        msg = f"NRTM query for {self.source} was rejected by the mirror server: {' '.join(errors)}"
        logger.error(msg)
        self.database_handler.record_mirror_error(self.source, msg)
        return True

    def _handle_possible_start_line(self, line: str) -> bool:
        """Check whether a line is an NRTM START line, and if so, handle it."""
        start_line_match = nrtm_start_line_re.match(line)
        if not start_line_match:
            return False

        if self.nrtm_source:  # nrtm_source can only be defined if this is a second START line
            msg = (
                f"Encountered second START line in NRTM stream, first was {self.source} "
                f"{self.first_serial}-{self.last_serial}, new line is: {line}"
            )
            self.database_handler.record_mirror_error(self.source, msg)
            logger.error(msg)
            raise ValueError(msg)

        self.version = start_line_match.group("version")
        self.nrtm_source = start_line_match.group("source").upper()
        self.first_serial = int(start_line_match.group("first_serial"))
        self.last_serial = int(start_line_match.group("last_serial"))

        if self.source != self.nrtm_source:
            msg = (
                f"Invalid NRTM source in START line: expected {self.source} but found "
                f"{self.nrtm_source} in line: {line}"
            )
            self.database_handler.record_mirror_error(self.source, msg)
            logger.error(msg)
            raise ValueError(msg)

        if self.version not in ["1", "3"]:
            msg = f"Invalid NRTM version {self.version} in START line: {line}"
            self.database_handler.record_mirror_error(self.source, msg)
            logger.error(msg)
            raise ValueError(msg)

        logger.debug(
            f"Found valid start line for {self.source}, range {self.first_serial}-{self.last_serial}"
        )

        return True

    def _handle_operation(self, current_paragraph: str, paragraphs) -> None:
        """Handle a single ADD/DEL operation."""
        if not self.nrtm_source:
            msg = (
                "Encountered operation before valid NRTM START line, paragraph encountered:"
                f" {current_paragraph}"
            )
            self.database_handler.record_mirror_error(self.source, msg)
            logger.error(msg)
            raise ValueError(msg)

        if self._current_op_serial == -1:
            self._current_op_serial = self.first_serial
        else:
            self._current_op_serial += 1

        if " " in current_paragraph:
            operation_str, line_serial_str = current_paragraph.split(" ")
            line_serial = int(line_serial_str)
            # Gaps are allowed, but the line serial can never be lower, as that
            # means operations are served in the wrong order.
            if line_serial < self._current_op_serial:
                msg = (
                    f"Invalid NRTM serial for {self.source}: ADD/DEL has serial {line_serial}, "
                    f"expected at least {self._current_op_serial}"
                )
                logger.error(msg)
                self.database_handler.record_mirror_error(self.source, msg)
                raise ValueError(msg)
            self._current_op_serial = line_serial
        else:
            operation_str = current_paragraph.strip()

        operation = DatabaseOperation(operation_str)
        object_text = next(paragraphs)
        nrtm_operation = NRTMOperation(
            source=self.source,
            operation=operation,
            serial=self._current_op_serial,
            object_text=object_text,
            strict_validation_key_cert=self.strict_validation_key_cert,
            rpki_aware=self.rpki_aware,
            object_class_filter=self.object_class_filter,
        )
        self.operations.append(nrtm_operation)
