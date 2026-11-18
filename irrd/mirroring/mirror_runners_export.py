import gzip
import logging
import os
from pathlib import Path

from irrd.conf import get_setting
from irrd.storage.database_handler import DatabaseHandler
from irrd.storage.queries import DatabaseStatusQuery, RPSLDatabaseQuery
from irrd.utils.text import dummify_object_text as dummify_object_text_func
from irrd.utils.text import remove_auth_hashes as remove_auth_hashes_func

EXPORT_PERMISSIONS = 0o644

logger = logging.getLogger(__name__)


class SourceExportRunner:
    """
    This SourceExportRunner is the entry point for the export process
    for a single source.

    A gzipped file will be created in the export_destination directory
    with the contents of the source, along with a CURRENTSERIAL file.

    The contents of the source are first written to a temporary file in the
    same directory, and then atomically replaced in place.
    """

    def __init__(self, source: str) -> None:
        self.source = source

    def run(self) -> None:
        self.database_handler = DatabaseHandler()
        try:
            export_destination = get_setting(f"sources.{self.source}.export_destination")
            if export_destination:
                logger.info(f"Starting a source export for {self.source} to {export_destination}")
                self._export(export_destination)

            export_destination_unfiltered = get_setting(
                f"sources.{self.source}.export_destination_unfiltered"
            )
            if export_destination_unfiltered:
                logger.info(
                    f"Starting an unfiltered source export for {self.source} "
                    f"to {export_destination_unfiltered}"
                )
                self._export(export_destination_unfiltered, remove_auth_hashes=False, dummify_object=False)

            self.database_handler.commit()
        except Exception as exc:
            logger.error(
                f"An exception occurred while attempting to run an export for {self.source}: {exc}",
                exc_info=exc,
            )
        finally:
            self.database_handler.close()

    def _export(self, export_destination, remove_auth_hashes=True, dummify_object=True):
        filename_export = Path(export_destination) / f"{self.source.lower()}.db.gz"
        filename_serial = Path(export_destination) / f"{self.source.upper()}.CURRENTSERIAL"
        filename_tmp = Path(export_destination) / f".{self.source.lower()}.db.gz"

        query = DatabaseStatusQuery().source(self.source)

        try:
            serial = next(self.database_handler.execute_query(query))["serial_newest_seen"]
        except StopIteration:
            serial = None

        try:
            fd = os.open(filename_tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with (
                os.fdopen(fd, "wb") as raw,
                gzip.GzipFile(filename=filename_export.name, mode="wb", fileobj=raw) as fh,
            ):
                query = RPSLDatabaseQuery().sources([self.source]).default_suppression()
                for obj in self.database_handler.execute_query(query):
                    object_text = obj["object_text"]
                    if remove_auth_hashes:
                        object_text = remove_auth_hashes_func(object_text)

                    if dummify_object:
                        object_text = dummify_object_text_func(
                            object_text, obj["object_class"], self.source, obj["rpsl_pk"]
                        )
                    object_bytes = object_text.encode("utf-8")
                    fh.write(object_bytes + b"\n")
                fh.write(b"# EOF\n")

            os.chmod(filename_tmp, EXPORT_PERMISSIONS)
            if filename_serial.exists():
                os.unlink(filename_serial)
            os.replace(filename_tmp, filename_export)
        except Exception:
            filename_tmp.unlink(missing_ok=True)
            raise

        if serial is not None:
            with open(filename_serial, "w") as fh:
                fh.write(str(serial))
            os.chmod(filename_serial, EXPORT_PERMISSIONS)

        self.database_handler.record_serial_exported(self.source, serial)
        logger.info(
            f"Export for {self.source} complete at serial {serial}, stored in {filename_export} /"
            f" {filename_serial}"
        )
