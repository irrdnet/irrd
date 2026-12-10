import threading
import time
from unittest.mock import Mock

import pytest
import valkey

from irrd.utils.test_utils import flatten_mock_calls, make_mock_dh

from ..preload import (
    REDIS_KEY_PK_SOURCE_SEPARATOR,
    REDIS_PRELOAD_ALL_MESSAGE,
    REDIS_PRELOAD_ALL_SOURCES_MESSAGE,
    SENTINEL_HASH_CREATED,
    PersistentPubSubWorkerThread,
    Preloader,
    PreloadStoreManager,
    PreloadUpdater,
    SetMembers,
    sources_from_message,
)
from ..queries import RPSLDatabaseQuery

# Use different stores in tests
TEST_REDIS_ORIGIN_ROUTE4_STORE_KEY = "TEST-irrd-preload-origin-route4"
TEST_REDIS_ORIGIN_ROUTE6_STORE_KEY = "TEST-irrd-preload-origin-route6"
TEST_REDIS_AS_SET_STORE_KEY = "TEST-irrd-preload-as-set"
TEST_REDIS_ROUTE_SET_STORE_KEY = "TEST-irrd-preload-route-set"
TEST_REDIS_PRELOAD_RELOAD_CHANNEL = "TEST-irrd-preload-reload-channel"
TEST_REDIS_PRELOAD_COMPLETE_CHANNEL = "TEST-irrd-preload-complete-channel"


@pytest.fixture()
def mock_preload_updater(monkeypatch, config_override):
    mock_preload_updater = Mock(spec=PreloadUpdater)
    monkeypatch.setattr("irrd.storage.preload.PreloadUpdater", mock_preload_updater)
    yield mock_preload_updater


@pytest.fixture()
def mock_redis_keys(monkeypatch, config_override):
    monkeypatch.setattr(
        "irrd.storage.preload.REDIS_ORIGIN_ROUTE4_STORE_KEY", TEST_REDIS_ORIGIN_ROUTE4_STORE_KEY
    )
    monkeypatch.setattr(
        "irrd.storage.preload.REDIS_ORIGIN_ROUTE6_STORE_KEY", TEST_REDIS_ORIGIN_ROUTE6_STORE_KEY
    )
    monkeypatch.setattr("irrd.storage.preload.REDIS_AS_SET_STORE_KEY", TEST_REDIS_AS_SET_STORE_KEY)
    monkeypatch.setattr("irrd.storage.preload.REDIS_ROUTE_SET_STORE_KEY", TEST_REDIS_ROUTE_SET_STORE_KEY)
    monkeypatch.setattr(
        "irrd.storage.preload.REDIS_PRELOAD_RELOAD_CHANNEL", TEST_REDIS_PRELOAD_RELOAD_CHANNEL
    )
    monkeypatch.setattr(
        "irrd.storage.preload.REDIS_PRELOAD_COMPLETE_CHANNEL", TEST_REDIS_PRELOAD_COMPLETE_CHANNEL
    )


class TestPreloading:
    def test_load_reload_thread_management(self, mock_preload_updater, mock_redis_keys):
        preload_manager = PreloadStoreManager()

        preload_manager_thread = threading.Thread(target=preload_manager.main, daemon=True)
        preload_manager_thread.start()
        time.sleep(1)
        assert mock_preload_updater.mock_calls[0][0] == ""
        assert mock_preload_updater.mock_calls[0][1][0] == preload_manager
        assert mock_preload_updater.mock_calls[0][1][1] == preload_manager._reload_lock
        assert mock_preload_updater.mock_calls[1][0] == "().start"
        assert len(mock_preload_updater.mock_calls) == 2
        assert len(preload_manager._threads) == 1
        mock_preload_updater.reset_mock()

        preload_manager.perform_reload(REDIS_PRELOAD_ALL_MESSAGE)

        assert mock_preload_updater.mock_calls[0][0] == "().add_sources"
        assert mock_preload_updater.mock_calls[1][0] == "().is_alive"
        assert mock_preload_updater.mock_calls[2][0] == ""
        assert mock_preload_updater.mock_calls[2][1][0] == preload_manager
        assert mock_preload_updater.mock_calls[3][0] == "().start"
        assert len(mock_preload_updater.mock_calls) == 4
        assert len(preload_manager._threads) == 2
        mock_preload_updater.reset_mock()

        # Two threads already running, do nothing
        preload_manager.perform_reload(REDIS_PRELOAD_ALL_MESSAGE)

        assert mock_preload_updater.mock_calls[0][0] == "().add_sources"
        assert mock_preload_updater.mock_calls[1][0] == "().add_sources"
        assert mock_preload_updater.mock_calls[2][0] == "().is_alive"
        assert mock_preload_updater.mock_calls[3][0] == "().is_alive"
        assert len(mock_preload_updater.mock_calls) == 4
        assert len(preload_manager._threads) == 2
        mock_preload_updater.reset_mock()

        # Assume all threads are dead
        for thread in preload_manager._threads:
            thread.is_alive = lambda: False

        # Reload through the redis channel. First call is ignored, inetnums are not relevant.
        Preloader().signal_reload({"inetnum"})
        Preloader().signal_reload({"route"}, {"TEST1"})
        Preloader().signal_reload()
        time.sleep(0.5)

        # As all threads are considered dead, a new thread should be started,
        # for the sources included in the signal.
        calls = flatten_mock_calls(mock_preload_updater)
        assert ["start", (), {}] in calls
        assert [call[1][5] for call in calls if call[0] == ""] == [{"TEST1"}, None]
        assert ["add_sources", ({"TEST1"},), {}] in calls

        # Listen() on redis is blocking, unblock it after setting terminate
        preload_manager.terminate = True
        Preloader().signal_reload()

    def test_set_members(self, mock_redis_keys):
        preloader = Preloader()
        preload_manager = PreloadStoreManager()

        # Wait for the preloader instance to start listening on pubsub
        time.sleep(1)

        # route store needs to be created to unlock memory loading in Preloader
        preload_manager.update_route_store({}, {})
        preload_manager.update_as_set_store(
            {
                f"TEST1{REDIS_KEY_PK_SOURCE_SEPARATOR}AS-SET1": {"AS65530"},
                f"TEST2{REDIS_KEY_PK_SOURCE_SEPARATOR}AS-SET2": {"AS65531", "AS65532"},
            }
        )
        preload_manager.update_route_set_store(
            {
                f"TEST1{REDIS_KEY_PK_SOURCE_SEPARATOR}RS-SET1": {"192.0.2.0/25"},
                f"TEST2{REDIS_KEY_PK_SOURCE_SEPARATOR}RS-SET2": {"192.0.2.128/25", "198.51.100.0/25"},
            }
        )
        preload_manager.signal_redis_store_updated()
        time.sleep(1)

        sources = ["TEST1", "TEST2"]
        classes = ["route-set", "as-set"]
        assert preloader.set_members("AS-NOTEXIST", sources, classes) is None
        assert preloader.set_members("AS-SET1", ["TEST2"], classes) is None
        assert preloader.set_members("RS-SET1", ["TEST2"], classes) is None
        assert preloader.set_members("AS-SET1", sources, ["route-set"]) is None
        assert preloader.set_members("RS-SET1", sources, ["as-set"]) is None
        assert preloader.set_members("AS-SET1", sources, classes) == SetMembers(["AS65530"], "as-set")
        assert preloader.set_members("AS-SET1", sources, classes) == SetMembers(["AS65530"], "as-set")
        assert preloader.set_members("AS-SET1", ["TEST1"], classes) == SetMembers(["AS65530"], "as-set")
        assert preloader.set_members("AS-set1", ["TEST1"], classes) == SetMembers(["AS65530"], "as-set")
        assert sorted(preloader.set_members("AS-SET2", sources, classes).members) == ["AS65531", "AS65532"]
        assert preloader.set_members("RS-SET1", sources, classes) == SetMembers(["192.0.2.0/25"], "route-set")
        assert preloader.set_members("RS-SET1", sources, ["route-set"]) == SetMembers(
            ["192.0.2.0/25"], "route-set"
        )
        assert preloader.set_members("RS-SET1", ["TEST1"], classes) == SetMembers(
            ["192.0.2.0/25"], "route-set"
        )
        assert sorted(preloader.set_members("RS-SET2", sources, classes).members) == sorted(
            ["192.0.2.128/25", "198.51.100.0/25"]
        )

    def test_routes_for_origins(self, mock_redis_keys):
        preloader = Preloader()
        preload_manager = PreloadStoreManager()

        # Wait for the preloader instance to start listening on pubsub
        time.sleep(1)

        preload_manager.update_route_store(
            {
                f"TEST2{REDIS_KEY_PK_SOURCE_SEPARATOR}AS65546": {"192.0.2.0/25"},
                f"TEST1{REDIS_KEY_PK_SOURCE_SEPARATOR}AS65547": {"192.0.2.128/25", "198.51.100.0/25"},
            },
            {
                f"TEST2{REDIS_KEY_PK_SOURCE_SEPARATOR}AS65547": {"2001:db8::/32"},
            },
        )
        preload_manager.signal_redis_store_updated()
        time.sleep(1)

        sources = ["TEST1", "TEST2"]
        assert preloader.routes_for_origins([], sources) == set()
        assert preloader.routes_for_origins(["AS65545"], sources) == set()
        assert preloader.routes_for_origins(["AS65546"], []) == set()
        assert preloader.routes_for_origins(["AS65546"], sources, 4) == {"192.0.2.0/25"}
        assert preloader.routes_for_origins(["AS65547"], sources, 4) == {"192.0.2.128/25", "198.51.100.0/25"}
        assert preloader.routes_for_origins(["AS65546"], sources, 6) == set()
        assert preloader.routes_for_origins(["AS65547"], sources, 6) == {"2001:db8::/32"}
        assert preloader.routes_for_origins(["AS65546"], sources) == {"192.0.2.0/25"}
        assert preloader.routes_for_origins(["AS65547"], sources) == {
            "192.0.2.128/25",
            "198.51.100.0/25",
            "2001:db8::/32",
        }
        assert preloader.routes_for_origins(["AS65547", "AS65546"], sources, 4) == {
            "192.0.2.0/25",
            "192.0.2.128/25",
            "198.51.100.0/25",
        }

        assert preloader.routes_for_origins(["AS65547", "AS65546"], ["TEST1"]) == {
            "192.0.2.128/25",
            "198.51.100.0/25",
        }
        assert preloader.routes_for_origins(["AS65547", "AS65546"], ["TEST2"]) == {
            "192.0.2.0/25",
            "2001:db8::/32",
        }

        with pytest.raises(ValueError) as ve:
            preloader.routes_for_origins(["AS65547"], [], 2)
        assert "Invalid IP version: 2" in str(ve.value)

    def test_source_scoped_updates(self, mock_redis_keys):
        preloader = Preloader()
        preload_manager = PreloadStoreManager()

        # Wait for the preloader instance to start listening on pubsub
        time.sleep(1)

        preload_manager.update_route_store(
            {
                f"TEST1{REDIS_KEY_PK_SOURCE_SEPARATOR}AS65546": {"192.0.2.0/25"},
                f"TEST2{REDIS_KEY_PK_SOURCE_SEPARATOR}AS65547": {"198.51.100.0/25"},
            },
            {},
        )
        preload_manager.signal_redis_store_updated()
        time.sleep(1)

        assert preloader.routes_for_origins(["AS65546"], ["TEST1"]) == {"192.0.2.0/25"}
        assert preloader.routes_for_origins(["AS65547"], ["TEST2"]) == {"198.51.100.0/25"}

        # An update for TEST1 only must remove the key that no longer exists
        # in TEST1, but keep the data for TEST2.
        preload_manager.update_route_store(
            {f"TEST1{REDIS_KEY_PK_SOURCE_SEPARATOR}AS65548": {"192.0.2.128/25"}}, {}, {"TEST1"}
        )
        preload_manager.signal_redis_store_updated({"TEST1"})
        time.sleep(1)

        assert set(preload_manager._redis_conn.hkeys(TEST_REDIS_ORIGIN_ROUTE4_STORE_KEY)) == {
            SENTINEL_HASH_CREATED,
            f"TEST1{REDIS_KEY_PK_SOURCE_SEPARATOR}AS65548".encode("ascii"),
            f"TEST2{REDIS_KEY_PK_SOURCE_SEPARATOR}AS65547".encode("ascii"),
        }
        assert preloader.routes_for_origins(["AS65546"], ["TEST1"]) == set()
        assert preloader.routes_for_origins(["AS65548"], ["TEST1"]) == {"192.0.2.128/25"}
        assert preloader.routes_for_origins(["AS65547"], ["TEST2"]) == {"198.51.100.0/25"}

        # A preloader that has not loaded any data yet must load all sources,
        # even when the update is scoped to a single source.
        new_preloader = Preloader()
        time.sleep(1)
        preload_manager.signal_redis_store_updated({"TEST1"})
        time.sleep(1)

        assert new_preloader.routes_for_origins(["AS65547"], ["TEST2"]) == {"198.51.100.0/25"}


def test_sources_from_message():
    assert sources_from_message("") is None
    assert sources_from_message(REDIS_PRELOAD_ALL_SOURCES_MESSAGE) is None
    # Legacy message from older PreloadStoreManager versions
    assert sources_from_message("complete") is None
    assert sources_from_message("TEST1,TEST2") == {"TEST1", "TEST2"}


def test_pubsub_thread_reloads_after_reconnect(monkeypatch):
    # A redis error may have cost the thread a message, so it reloads all sources
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    callback = Mock()
    pubsub = Mock()
    thread = PersistentPubSubWorkerThread(callback=callback, pubsub=pubsub, sleep_time=0)
    messages = 0

    def get_message(**kwargs):
        nonlocal messages
        messages += 1
        if messages == 1:
            raise valkey.ConnectionError()
        thread._running.clear()

    pubsub.get_message = get_message

    thread.run()

    assert flatten_mock_calls(callback) == [["", (), {}]]
    assert not thread.should_reload


def test_clear_existing_data(mock_redis_keys):
    preload_manager = PreloadStoreManager()
    preload_manager.update_route_store({"TEST1_AS65546": {"192.0.2.0/25"}}, {})
    preload_manager.update_as_set_store({"TEST1_AS-SET1": {"AS65530"}})
    preload_manager.update_route_set_store({"TEST1_RS-SET1": {"192.0.2.0/25"}})

    preload_manager._clear_existing_data()

    assert not preload_manager._redis_conn.exists(
        TEST_REDIS_ORIGIN_ROUTE4_STORE_KEY,
        TEST_REDIS_ORIGIN_ROUTE6_STORE_KEY,
        TEST_REDIS_AS_SET_STORE_KEY,
        TEST_REDIS_ROUTE_SET_STORE_KEY,
    )


class TestPreloadUpdater:
    def test_preload_updater(self, monkeypatch):
        mock_database_handler = make_mock_dh()
        mock_database_query = Mock(spec=RPSLDatabaseQuery)
        monkeypatch.setattr(
            "irrd.storage.preload.RPSLDatabaseQuery",
            lambda column_names, enable_ordering: mock_database_query,
        )
        mock_reload_lock = Mock()
        mock_preload_obj = Mock()

        mock_query_result = iter(
            [
                [
                    {
                        "ip_version": 4,
                        "ip_first": "192.0.2.0",
                        "prefix_length": 25,
                        "asn_first": 65546,
                        "source": "TEST1",
                    },
                    {
                        "ip_version": 4,
                        "ip_first": "192.0.2.128",
                        "prefix_length": 25,
                        "asn_first": 65547,
                        "source": "TEST1",
                    },
                    {
                        "ip_version": 4,
                        "ip_first": "198.51.100.0",
                        "prefix_length": 25,
                        "asn_first": 65547,
                        "source": "TEST1",
                    },
                    {
                        "ip_version": 6,
                        "ip_first": "2001:db8::",
                        "prefix_length": 32,
                        "asn_first": 65547,
                        "source": "TEST2",
                    },
                ],
                [
                    {
                        "rpsl_pk": "AS-SET1",
                        "parsed_data": {"members": ["AS65530"], "mbrs-by-ref": ["TEST-MNT"]},
                        "source": "TEST1",
                    },
                    {
                        "rpsl_pk": "AS-SET-ANY",
                        "parsed_data": {"members": ["AS65530"], "mbrs-by-ref": ["ANY"]},
                        "source": "TEST1",
                    },
                ],
                [
                    {
                        "object_class": "aut-num",
                        "parsed_data": {
                            "aut-num": "AS65531",
                            "member-of": ["AS-SET1", "AS-SET-NOT-EXIST"],
                            "mnt-by": ["TEST-MNT"],
                        },
                        "source": "TEST1",
                    },
                    {
                        "object_class": "aut-num",
                        "parsed_data": {
                            "aut-num": "AS65532",
                            "member-of": ["AS-SET-ANY"],
                            "mnt-by": ["OTHER-MNT"],
                        },
                        "source": "TEST1",
                    },
                    {
                        "object_class": "aut-num",
                        "parsed_data": {
                            "aut-num": "AS65533",
                            "member-of": ["AS-SET1"],
                            "mnt-by": ["OTHER-MNT"],
                        },
                        "source": "TEST1",
                    },
                    {
                        "object_class": "aut-num",
                        "parsed_data": {
                            "aut-num": "AS65534",
                            "member-of": "AS-SET1",
                            "mnt-by": "TEST-MNT",
                        },
                        "source": "OTHER-SOURCE",
                    },
                ],
                [
                    {
                        "rpsl_pk": "RS-SET1",
                        "parsed_data": {
                            "members": ["192.0.2.0/25"],
                            "mp-members": ["2001:db8:1::/48"],
                            "mbrs-by-ref": ["TEST-MNT"],
                        },
                        "source": "TEST1",
                    },
                ],
                [
                    {
                        "object_class": "route",
                        "parsed_data": {
                            "route": "192.0.2.128/25",
                            "member-of": ["RS-SET1"],
                            "mnt-by": ["TEST-MNT"],
                        },
                        "source": "TEST1",
                    },
                    {
                        "object_class": "route6",
                        "parsed_data": {
                            "route6": "2001:db8:2::/48",
                            "member-of": ["RS-SET1"],
                            "mnt-by": ["TEST-MNT"],
                        },
                        "source": "TEST1",
                    },
                ],
            ]
        )
        mock_database_handler.execute_query = lambda query: next(mock_query_result)
        PreloadUpdater(mock_preload_obj, mock_reload_lock, True, True, True).run(mock_database_handler)

        assert flatten_mock_calls(mock_reload_lock) == [["acquire", (), {}], ["release", (), {}]]
        assert flatten_mock_calls(mock_database_query) == [
            ["object_classes", (["route", "route6"],), {}],
            ["default_suppression", (), {}],
            ["object_classes", (["as-set"],), {}],
            ["default_suppression", (), {}],
            ["lookup_attr", ("member-of", True), {}],
            ["object_classes", (["aut-num"],), {}],
            ["default_suppression", (), {}],
            ["object_classes", (["route-set"],), {}],
            ["default_suppression", (), {}],
            ["lookup_attr", ("member-of", True), {}],
            ["object_classes", (["route", "route6"],), {}],
            ["default_suppression", (), {}],
        ]

        assert flatten_mock_calls(mock_preload_obj) == [
            [
                "update_route_store",
                (
                    {
                        f"TEST1{REDIS_KEY_PK_SOURCE_SEPARATOR}AS65546": {"192.0.2.0/25"},
                        f"TEST1{REDIS_KEY_PK_SOURCE_SEPARATOR}AS65547": {
                            "192.0.2.128/25",
                            "198.51.100.0/25",
                        },
                    },
                    {f"TEST2{REDIS_KEY_PK_SOURCE_SEPARATOR}AS65547": {"2001:db8::/32"}},
                    None,
                ),
                {},
            ],
            [
                "update_as_set_store",
                (
                    {
                        "TEST1_AS-SET-ANY": {"AS65530", "AS65532"},
                        "TEST1_AS-SET1": {"AS65530", "AS65531"},
                    },
                    None,
                ),
                {},
            ],
            [
                "update_route_set_store",
                (
                    {
                        "TEST1_RS-SET1": {
                            "192.0.2.0/25",
                            "192.0.2.128/25",
                            "2001:db8:1::/48",
                            "2001:db8:2::/48",
                        },
                    },
                    None,
                ),
                {},
            ],
            ["signal_redis_store_updated", (None,), {}],
        ]

    def test_preload_updater_single_source(self, monkeypatch):
        mock_database_handler = make_mock_dh()
        mock_database_query = Mock(spec=RPSLDatabaseQuery)
        monkeypatch.setattr(
            "irrd.storage.preload.RPSLDatabaseQuery",
            lambda column_names, enable_ordering: mock_database_query,
        )
        mock_preload_obj = Mock()
        mock_database_handler.execute_query = lambda query: []

        PreloadUpdater(mock_preload_obj, Mock(), True, True, True, {"TEST1"}).run(mock_database_handler)

        # Routes, as-sets, as-set members, route-sets and route-set members
        assert flatten_mock_calls(mock_database_query).count(["sources", (["TEST1"],), {}]) == 5
        assert [(call[0], call[1][-1]) for call in flatten_mock_calls(mock_preload_obj)] == [
            ("update_route_store", {"TEST1"}),
            ("update_as_set_store", {"TEST1"}),
            ("update_route_set_store", {"TEST1"}),
            ("signal_redis_store_updated", {"TEST1"}),
        ]

    def test_add_sources(self):
        updater = PreloadUpdater(Mock(), Mock(), True, True, True, {"TEST1"})

        updater.add_sources({"TEST2"})
        assert updater.sources == {"TEST1", "TEST2"}

        updater.add_sources(None)
        assert updater.sources is None
        updater.add_sources({"TEST3"})
        assert updater.sources is None

    def test_preload_updater_failure(self, caplog):
        mock_database_handler = make_mock_dh()
        mock_database_handler.execute_query = Mock(side_effect=RuntimeError("expected"))
        mock_reload_lock = Mock()
        mock_preload_obj = Mock()
        PreloadUpdater(mock_preload_obj, mock_reload_lock, True, True, True).run(mock_database_handler)

        assert "Updating preload store failed" in caplog.text
        assert flatten_mock_calls(mock_reload_lock) == [["acquire", (), {}], ["release", (), {}]]
