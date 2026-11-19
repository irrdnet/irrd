import gzip
import os
from itertools import cycle, repeat
from pathlib import Path
from unittest.mock import Mock

import pytest

from irrd.utils.test_utils import flatten_mock_calls

from ..mirror_runners_export import EXPORT_PERMISSIONS, SourceExportRunner


class TestSourceExportRunner:
    def test_export(self, tmpdir, config_override, monkeypatch, caplog):
        config_override(
            {
                "sources": {
                    "TEST": {
                        "export_destination": str(tmpdir),
                        "nrtm_dummified_object_classes": "mntner",
                        "nrtm_dummified_attributes": {
                            "descr": "Dummy description for %s",
                        },
                    }
                }
            }
        )

        mock_dh = Mock()
        mock_dq = Mock()
        mock_dsq = Mock()

        monkeypatch.setattr("irrd.mirroring.mirror_runners_export.DatabaseHandler", lambda: mock_dh)
        monkeypatch.setattr("irrd.mirroring.mirror_runners_export.RPSLDatabaseQuery", lambda: mock_dq)
        monkeypatch.setattr("irrd.mirroring.mirror_runners_export.DatabaseStatusQuery", lambda: mock_dsq)

        responses = cycle(
            [
                repeat({"serial_newest_seen": "424242"}),
                [
                    # The CRYPT-PW hash must not appear in the output
                    {
                        "object_text": "object 1 🦄\ndescr: description\nauth: CRYPT-PW foobar\n",
                        "object_class": "mntner",
                        "rpsl_pk": "TEST-MNT",
                    },
                    {"object_text": "object 2 🌈\n", "object_class": "person", "rpsl_pk": "PERSON-TEST"},
                ],
            ]
        )
        mock_dh.execute_query = lambda q: next(responses)

        runner = SourceExportRunner("TEST")
        runner.run()
        runner.run()

        serial_filename = tmpdir + "/TEST.CURRENTSERIAL"
        assert oct(os.lstat(serial_filename).st_mode)[-3:] == oct(EXPORT_PERMISSIONS)[-3:]
        with open(serial_filename) as fh:
            assert fh.read() == "424242"

        export_filename = tmpdir + "/test.db.gz"
        assert oct(os.lstat(export_filename).st_mode)[-3:] == oct(EXPORT_PERMISSIONS)[-3:]
        with gzip.open(export_filename) as fh:
            assert (
                fh.read().decode("utf-8")
                == "object 1 🦄\ndescr:          Dummy description for TEST-MNT\nauth: CRYPT-PW DummyValue  #"
                " Filtered for security\n\nobject 2 🌈\n\n# EOF\n"
            )

        assert flatten_mock_calls(mock_dh) == [
            ["record_serial_exported", ("TEST", "424242"), {}],
            ["commit", (), {}],
            ["close", (), {}],
            ["record_serial_exported", ("TEST", "424242"), {}],
            ["commit", (), {}],
            ["close", (), {}],
        ]
        assert flatten_mock_calls(mock_dq) == [
            ["sources", (["TEST"],), {}],
            ["default_suppression", (), {}],
            ["sources", (["TEST"],), {}],
            ["default_suppression", (), {}],
        ]
        assert sorted(p.name for p in Path(tmpdir).iterdir()) == ["TEST.CURRENTSERIAL", "test.db.gz"]
        assert "Starting a source export for TEST" in caplog.text
        assert "Export for TEST complete" in caplog.text

    def test_export_unfiltered(self, tmpdir, config_override, monkeypatch, caplog):
        config_override(
            {
                "sources": {
                    "TEST": {
                        "export_destination_unfiltered": str(tmpdir),
                    }
                }
            }
        )

        mock_dh = Mock()
        mock_dq = Mock()
        mock_dsq = Mock()

        monkeypatch.setattr("irrd.mirroring.mirror_runners_export.DatabaseHandler", lambda: mock_dh)
        monkeypatch.setattr("irrd.mirroring.mirror_runners_export.RPSLDatabaseQuery", lambda: mock_dq)
        monkeypatch.setattr("irrd.mirroring.mirror_runners_export.DatabaseStatusQuery", lambda: mock_dsq)

        responses = cycle(
            [
                repeat({"serial_newest_seen": "424242"}),
                [
                    # The CRYPT-PW hash should appear in the output
                    {
                        "object_text": "object 1 🦄\nauth: CRYPT-PW foobar\n",
                        "object_class": "mntner",
                        "rpsl_pk": "TEST-MNT",
                    },
                    {"object_text": "object 2 🌈\n", "object_class": "person", "rpsl_pk": "PERSON-TEST"},
                ],
            ]
        )
        mock_dh.execute_query = lambda q: next(responses)

        runner = SourceExportRunner("TEST")
        runner.run()

        serial_filename = tmpdir + "/TEST.CURRENTSERIAL"
        assert oct(os.lstat(serial_filename).st_mode)[-3:] == oct(EXPORT_PERMISSIONS)[-3:]
        with open(serial_filename) as fh:
            assert fh.read() == "424242"

        export_filename = tmpdir + "/test.db.gz"
        assert oct(os.lstat(export_filename).st_mode)[-3:] == oct(EXPORT_PERMISSIONS)[-3:]
        with gzip.open(export_filename) as fh:
            assert fh.read().decode("utf-8") == "object 1 🦄\nauth: CRYPT-PW foobar\n\nobject 2 🌈\n\n# EOF\n"

    def test_failure(self, tmpdir, config_override, monkeypatch, caplog):
        config_override(
            {
                "sources": {
                    "TEST": {
                        "export_destination": str(tmpdir),
                    }
                }
            }
        )

        mock_dh = Mock()
        mock_dsq = Mock()
        monkeypatch.setattr("irrd.mirroring.mirror_runners_export.DatabaseHandler", lambda: mock_dh)
        monkeypatch.setattr("irrd.mirroring.mirror_runners_export.DatabaseStatusQuery", lambda: mock_dsq)
        mock_dh.execute_query = Mock(side_effect=ValueError("expected-test-error"))

        runner = SourceExportRunner("TEST")
        runner.run()

        assert "An exception occurred while attempting to run an export for TEST" in caplog.text
        assert "expected-test-error" in caplog.text

    def test_failed_export_keeps_previous_files(self, tmpdir):
        (Path(tmpdir) / "test.db.gz").write_bytes(b"previous export")
        (Path(tmpdir) / "TEST.CURRENTSERIAL").write_text("424241")

        runner = SourceExportRunner("TEST")
        # The serial query succeeds, the query for the objects to export does not
        runner.database_handler = Mock(
            execute_query=Mock(
                side_effect=[iter([{"serial_newest_seen": "424242"}]), ValueError("expected-test-error")]
            )
        )
        with pytest.raises(ValueError):
            runner._export(str(tmpdir))

        assert (Path(tmpdir) / "test.db.gz").read_bytes() == b"previous export"
        assert (Path(tmpdir) / "TEST.CURRENTSERIAL").read_text() == "424241"
        assert sorted(p.name for p in Path(tmpdir).iterdir()) == ["TEST.CURRENTSERIAL", "test.db.gz"]

    def test_export_no_serial(self, tmpdir, config_override, monkeypatch, caplog):
        config_override(
            {
                "sources": {
                    "TEST": {
                        "export_destination": str(tmpdir),
                    }
                }
            }
        )

        mock_dh = Mock()
        mock_dq = Mock()
        mock_dsq = Mock()

        monkeypatch.setattr("irrd.mirroring.mirror_runners_export.DatabaseHandler", lambda: mock_dh)
        monkeypatch.setattr("irrd.mirroring.mirror_runners_export.RPSLDatabaseQuery", lambda: mock_dq)
        monkeypatch.setattr("irrd.mirroring.mirror_runners_export.DatabaseStatusQuery", lambda: mock_dsq)

        responses = cycle(
            [
                iter([]),
                [
                    # The CRYPT-PW hash must not appear in the output
                    {
                        "object_text": "object 1 🦄\nauth: CRYPT-PW foobar\n",
                        "object_class": "mntner",
                        "rpsl_pk": "TEST-MNT",
                    },
                    {"object_text": "object 2 🌈\n", "object_class": "person", "rpsl_pk": "PERSON-TEST"},
                ],
            ]
        )
        mock_dh.execute_query = lambda q: next(responses)

        serial_filename = Path(tmpdir + "/TEST.CURRENTSERIAL")
        serial_filename.write_text("424241")

        runner = SourceExportRunner("TEST")
        runner.run()
        runner.run()

        assert not serial_filename.exists()

        export_filename = tmpdir + "/test.db.gz"
        with gzip.open(export_filename) as fh:
            assert (
                fh.read().decode("utf-8")
                == "object 1 🦄\nauth: CRYPT-PW DummyValue  # Filtered for security\n\nobject 2 🌈\n\n# EOF\n"
            )

        assert "Starting a source export for TEST" in caplog.text
        assert "Export for TEST complete" in caplog.text
