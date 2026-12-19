from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("nx_sms_sync", HERE / "nx-sms-sync.py")
assert SPEC and SPEC.loader
SYNC = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SYNC)


class ModemManagerSmsSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.pool = self.root / "pool"
        self.run = self.root / "run"
        (self.pool / "msg").mkdir(parents=True)
        (self.pool / "next_id").write_text("28\n", encoding="utf-8")
        (self.pool / "msg" / "000028").write_text(
            "id: 000028\n"
            "dir: mt\n"
            "status: read\n"
            "from: 10086\n"
            "scts: 2026-12-19 00:23:59+08:00\n"
            "\n"
            "old message\n",
            encoding="utf-8",
        )
        self.patches = [
            mock.patch.object(SYNC, "POOL", self.pool),
            mock.patch.object(SYNC, "RUN", self.run),
            mock.patch.object(SYNC, "STATUS", self.run / "status.json"),
            mock.patch.object(SYNC, "POOL_LOCK", self.pool / ".lock"),
            mock.patch.object(SYNC, "E5_SMS_INBOX", self.root / "inbox.json"),
            mock.patch.object(SYNC.time, "time", return_value=2000),
            mock.patch.object(
                SYNC,
                "storage_usage",
                return_value={"store": "SM", "used": 10, "total": 50},
            ),
            mock.patch.object(SYNC, "sim_pdu_groups", return_value=([], [])),
            mock.patch.object(SYNC, "delete_sms", return_value=True),
            mock.patch.object(SYNC, "delete_sim_index", return_value=True),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self) -> None:
        for patch in reversed(self.patches):
            patch.stop()
        self.temporary.cleanup()

    def modem(self, message_id: int) -> dict:
        return {
            "sms": {
                "content": {
                    "number": "10086100" if message_id == 6 else "106589666700",
                    "text": "new message" if message_id == 6 else "verification code",
                },
                "properties": {
                    "state": "received",
                    "pdu-type": "deliver",
                    "timestamp": "2026-12-19T16:21:34+08",
                    "storage": "sm",
                },
            }
        }

    def fake_mmcli(self, *args: str):
        if args == ("--messaging-list-sms",):
            return {
                "modem.messaging.sms": [
                    "/org/freedesktop/ModemManager1/SMS/6",
                    "/org/freedesktop/ModemManager1/SMS/7",
                ]
            }
        if args == ("-s", "6"):
            return self.modem(6)
        if args == ("-s", "7"):
            return self.modem(7)
        raise AssertionError(args)

    def test_imports_received_sms_and_deduplicates(self) -> None:
        with mock.patch.object(SYNC, "mmcli_json", side_effect=self.fake_mmcli):
            first = SYNC.sync_once()
            second = SYNC.sync_once()

        self.assertEqual(first["imported"], [29, 30])
        self.assertEqual(second["imported"], [])
        self.assertEqual((self.pool / "next_id").read_text().strip(), "30")
        record = (self.pool / "msg" / "000029").read_text(encoding="utf-8")
        self.assertIn("status: unread\n", record)
        self.assertIn("source: modemmanager\n", record)
        self.assertIn("from: 10086100\n", record)
        self.assertIn("scts: 2026-12-19 16:21:34+08:00\n", record)
        self.assertIn("\n\nnew message\n", record)
        status = json.loads((self.run / "status.json").read_text(encoding="utf-8"))
        self.assertTrue(status["ok"])
        self.assertEqual(status["scanned"], 2)

    def test_skips_non_received_or_incomplete_sms(self) -> None:
        invalid = {
            "sms": {
                "content": {"number": "10086", "text": ""},
                "properties": {
                    "state": "received",
                    "pdu-type": "deliver",
                    "timestamp": "2026-12-19T16:21:34+08",
                },
            }
        }

        def modem(*args):
            if args == ("--messaging-list-sms",):
                return {
                    "modem.messaging.sms": [
                        "/org/freedesktop/ModemManager1/SMS/0",
                    ]
                }
            return invalid

        with mock.patch.object(SYNC, "mmcli_json", side_effect=modem):
            result = SYNC.sync_once()

        self.assertEqual(result["imported"], [])
        self.assertEqual((self.pool / "next_id").read_text().strip(), "28")
        self.assertFalse((self.pool / "msg" / "000029").exists())

    def test_deleted_local_message_is_not_reimported(self) -> None:
        message = self.modem(6)
        legacy = SYNC.legacy_fingerprint(
            {
                "number": "10086100",
                "time": "2026-12-19 16:21:34+08:00",
                "text": "new message",
            }
        )
        (self.pool / "deleted").write_text(legacy + "\n", encoding="utf-8")

        def modem(*args):
            if args == ("--messaging-list-sms",):
                return {
                    "modem.messaging.sms": [
                        "/org/freedesktop/ModemManager1/SMS/6",
                    ]
                }
            return message

        with mock.patch.object(SYNC, "mmcli_json", side_effect=modem):
            result = SYNC.sync_once()

        self.assertEqual(result["imported"], [])
        self.assertFalse((self.pool / "msg" / "000029").exists())

    def test_timestamp_normalization(self) -> None:
        self.assertEqual(
            SYNC.normalize_timestamp("2026-12-19T16:21:34+08"),
            "2026-12-19 16:21:34+08:00",
        )
        self.assertEqual(
            SYNC.normalize_timestamp("2026-12-19T16:21:34+08:00"),
            "2026-12-19 16:21:34+08:00",
        )
        self.assertIsNone(SYNC.normalize_timestamp("invalid"))

    def test_releases_only_durable_messages_when_storage_is_full(self) -> None:
        with mock.patch.object(SYNC, "mmcli_json", side_effect=self.fake_mmcli), \
             mock.patch.object(SYNC, "storage_usage") as usage, \
             mock.patch.object(SYNC, "delete_sms", return_value=True) as delete:
            usage.side_effect = [
                {"store": "SM", "used": 50, "total": 50},
                {"store": "SM", "used": 48, "total": 50},
            ]
            result = SYNC.sync_once()

        self.assertEqual(result["deleted"], [6, 7])
        self.assertEqual(delete.call_args_list, [mock.call(6), mock.call(7)])

    def test_tombstoned_message_is_not_deleted_from_sim(self) -> None:
        message = self.modem(6)
        legacy = SYNC.legacy_fingerprint(
            {
                "number": "10086100",
                "time": "2026-12-19 16:21:34+08:00",
                "text": "new message",
            }
        )
        (self.pool / "deleted").write_text(legacy + "\n", encoding="utf-8")

        def modem(*args):
            if args == ("--messaging-list-sms",):
                return {
                    "modem.messaging.sms": [
                        "/org/freedesktop/ModemManager1/SMS/6",
                    ]
                }
            return message

        with mock.patch.object(SYNC, "mmcli_json", side_effect=modem), \
             mock.patch.object(SYNC, "storage_usage") as usage, \
             mock.patch.object(SYNC, "delete_sms", return_value=True) as delete:
            usage.side_effect = [
                {"store": "SM", "used": 50, "total": 50},
                {"store": "SM", "used": 50, "total": 50},
            ]
            result = SYNC.sync_once()

        self.assertEqual(result["deleted"], [])
        delete.assert_not_called()

    def test_imports_complete_sim_pdu_group_and_releases_only_its_parts(self) -> None:
        group = {
            "number": "10086100",
            "time": "2026-12-19T17:40:01+08:00",
            "text": "完整多片短信",
            "state": "received",
            "parts": [
                {"index": 39, "fingerprint": "a", "pdu": "00"},
                {"index": 40, "fingerprint": "b", "pdu": "01"},
            ],
        }
        incomplete = {
            "number": "106589666700",
            "time": "2026-12-19T17:40:02+08:00",
            "text": "缺失分片",
            "state": "receiving",
            "parts": [{"index": 43, "fingerprint": "c", "pdu": "02"}],
        }
        with mock.patch.object(
            SYNC, "sim_pdu_groups", return_value=([group, incomplete], [])
        ), mock.patch.object(SYNC, "sms_ids", return_value=[]), \
             mock.patch.object(SYNC, "storage_usage") as usage, \
             mock.patch.object(SYNC, "delete_sim_index", return_value=True) as delete:
            usage.side_effect = [
                {"store": "SM", "used": 50, "total": 50},
                {"store": "SM", "used": 48, "total": 50},
            ]
            result = SYNC.sync_once()

        self.assertEqual(result["pdu_imported"], [29])
        self.assertEqual(result["pdu_deleted"], [39, 40])
        self.assertEqual(result["pdu_incomplete"], 1)
        self.assertEqual(result["errors"], 0)
        delete.assert_has_calls([mock.call(39), mock.call(40)])
        record = (self.pool / "msg" / "000029").read_text(encoding="utf-8")
        self.assertIn("source: sim-pdu\n", record)
        self.assertIn("sim_index: 39,40\n", record)
        self.assertIn("mm_id: \n", record)
        self.assertIn("\n\n完整多片短信\n", record)

    def test_complete_sim_pdu_is_not_imported_twice_or_deleted_when_tombstoned(self) -> None:
        group = {
            "number": "10086",
            "time": "2026-12-19T17:40:01+08:00",
            "text": "already stored",
            "state": "received",
            "parts": [{"index": 42, "fingerprint": "a", "pdu": "00"}],
        }
        legacy = SYNC.legacy_fingerprint(
            {
                "number": "10086",
                "time": "2026-12-19 17:40:01+08:00",
                "text": "already stored",
            }
        )
        (self.pool / "deleted").write_text(legacy + "\n", encoding="utf-8")
        with mock.patch.object(
            SYNC, "sim_pdu_groups", return_value=([group], [])
        ), mock.patch.object(SYNC, "sms_ids", return_value=[]), \
             mock.patch.object(SYNC, "storage_usage") as usage, \
             mock.patch.object(SYNC, "delete_sim_index") as delete:
            usage.return_value = {"store": "SM", "used": 50, "total": 50}
            result = SYNC.sync_once()

        self.assertEqual(result["pdu_imported"], [])
        self.assertEqual(result["pdu_deleted"], [])
        delete.assert_not_called()

    def test_mmcli_at_response_wrapper_is_unwrapped(self) -> None:
        self.assertEqual(
            SYNC.at_response_body("response: '+CMGL: 1,1,,20\r\n\r\n00'\n"),
            "+CMGL: 1,1,,20\r\n\r\n00",
        )

    def test_imports_upstream_e5_receiver_inbox_once(self) -> None:
        SYNC.E5_SMS_INBOX.write_text(
            json.dumps(
                {
                    "version": 1,
                    "messages": [
                        {
                            "id": 1000000000,
                            "card": 0,
                            "sim": "SIM1",
                            "number": "10086",
                            "text": "upstream receiver message",
                            "time": "2026-12-19T19:30:00+08:00",
                            "state": "received",
                            "direction": "in",
                            "unread": True,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.object(SYNC, "sms_ids", return_value=[]):
            first = SYNC.sync_once()
            second = SYNC.sync_once()

        self.assertEqual(first["inbox_scanned"], 1)
        self.assertEqual(first["inbox_imported"], [29])
        self.assertEqual(second["inbox_imported"], [])
        record = (self.pool / "msg" / "000029").read_text(encoding="utf-8")
        self.assertIn("source: e5-sms-receive\n", record)
        self.assertIn("scts: 2026-12-19 19:30:00+08:00\n", record)
        self.assertIn("\n\nupstream receiver message\n", record)

    def test_imports_outgoing_e5_receiver_message_as_sent(self) -> None:
        SYNC.E5_SMS_INBOX.write_text(
            json.dumps(
                {
                    "version": 1,
                    "messages": [
                        {
                            "id": 1000000001,
                            "card": 0,
                            "sim": "SIM1",
                            "number": "10010",
                            "text": "outgoing message",
                            "time": "2026-12-19T19:31:00+08:00",
                            "state": "sent",
                            "direction": "out",
                            "unread": False,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        with mock.patch.object(SYNC, "sms_ids", return_value=[]):
            result = SYNC.sync_once()
        record = (self.pool / "msg" / "000029").read_text(encoding="utf-8")
        self.assertEqual(result["inbox_imported"], [29])
        self.assertIn("dir: mo\nstatus: sent\n", record)
        self.assertIn("to: 10010\n", record)
        self.assertNotIn("from:", record)


if __name__ == "__main__":
    unittest.main()
