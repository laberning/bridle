"""Migrating session recordings to a later protocol version (python/bridle/migrate.py, SPECIFICATION.md §12.1)."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import jsonschema
import yaml

from bridle import bridle
from bridle import migrate
from bridle import session

FIXTURES = Path(__file__).resolve().parent / "migrate"
SCHEMA = yaml.safe_load((bridle.KSY_PATH.parent / "session.schema.yaml").read_text())
TOOL = "bridle-protocol 0.6.0"


def _load(name: str) -> tuple[dict, bytes]:
    return migrate.load_text(FIXTURES / name)


def _dump(recording: dict) -> str:
    return yaml.dump(recording, Dumper=session._NoAliasDumper, sort_keys=False, allow_unicode=True, width=100)


@contextlib.contextmanager
def _fixed_tool():
    with unittest.mock.patch.object(migrate, "tool_version", return_value=TOOL):
        yield


class Step05To06(unittest.TestCase):
    def setUp(self):
        self.recording, self.raw = _load("recording_0_5.yaml")

    def test_the_output_is_byte_exact(self):
        with _fixed_tool():
            migrated, steps = migrate.migrate(self.recording, self.raw, "0.6")
        self.assertEqual(steps, ["0.5->0.6"])
        self.assertEqual(_dump(migrated), (FIXTURES / "expected_0_6.yaml").read_text())

    def test_only_the_ready_messages_change_and_they_still_validate(self):
        migrated, _ = migrate.migrate(self.recording, self.raw, "0.6")
        for before, after in zip(self.recording["messages"], migrated["messages"]):
            if before["msg_type"] == "ready":
                self.assertEqual(after["fields"]["proto_minor"], 6)
                self.assertNotEqual(before["hex"], after["hex"])
                self.assertEqual({k: v for k, v in before["fields"].items() if k != "proto_minor"},
                                 {k: v for k, v in after["fields"].items() if k != "proto_minor"})
            else:
                self.assertEqual(before, after)
        self.assertEqual(session.hex_problems(migrated), [])
        jsonschema.validate(migrate.in_current_names(migrated), SCHEMA)
        self.assertEqual((migrated["protocol"], migrated["header"]["proto"]), ("0.6", "0.6"))

    def test_the_block_records_the_version_the_steps_the_tool_and_the_original(self):
        migrated, _ = migrate.migrate(self.recording, self.raw, "0.6")
        block = migrated["migrated"]
        self.assertEqual((block["from"], block["steps"]), ("0.5", ["0.5->0.6"]))
        self.assertEqual(block["original_sha256"], hashlib.sha256(self.raw).hexdigest())
        self.assertRegex(block["tool"], r"^bridle-protocol \d+\.\d+\.\d+$")
        self.assertEqual(list(migrated), ["protocol", "header", "source", "migrated", "messages"])

    def test_the_input_is_not_modified(self):
        before = copy.deepcopy(self.recording)
        migrate.migrate(self.recording, self.raw, "0.6")
        self.assertEqual(self.recording, before)

    def test_a_recording_already_at_the_target_comes_back_unchanged(self):
        migrated, _ = migrate.migrate(self.recording, self.raw, "0.6")
        again, steps = migrate.migrate(migrated, b"", "0.6")
        self.assertEqual((again, steps), (migrated, []))

    def test_a_ready_of_another_version_is_refused_naming_the_message(self):
        self.recording["messages"][0]["fields"]["proto_minor"] = 4
        with self.assertRaisesRegex(migrate.MigrationRefused, r"message 0: a ready reports protocol 0\.4, not 0\.5"):
            migrate.migrate(self.recording, self.raw, "0.6")

    def test_the_current_version_is_the_default_target(self):
        migrated, _ = migrate.migrate(self.recording, self.raw)
        self.assertEqual(migrated["protocol"], bridle.PROTO_VERSION)


class Step06To07(unittest.TestCase):
    def setUp(self):
        self.recording, self.raw = _load("recording_0_5.yaml")
        self.at_06, _ = migrate.migrate(self.recording, self.raw, "0.6")

    def test_only_the_ready_changes_and_it_validates(self):
        migrated, steps = migrate.migrate(self.at_06, b"", "0.7")
        self.assertEqual((steps, migrated["protocol"], migrated["header"]["proto"]), (["0.6->0.7"], "0.7", "0.7"))
        for before, after in zip(self.at_06["messages"], migrated["messages"]):
            if before["msg_type"] == "ready":
                self.assertEqual(after["fields"]["proto_minor"], 7)
                self.assertNotEqual(before["hex"], after["hex"])
            else:
                self.assertEqual(before, after)
        self.assertEqual(session.hex_problems(migrated), [])
        jsonschema.validate(migrate.in_current_names(migrated), SCHEMA)

    def test_the_output_is_byte_exact_and_a_short_stats_body_passes_through(self):
        recording, raw = _load("expected_0_6.yaml")
        with _fixed_tool():
            migrated, steps = migrate.migrate(recording, raw, "0.7")
        self.assertEqual(steps, ["0.6->0.7"])
        self.assertEqual(_dump(migrated), (FIXTURES / "expected_0_7.yaml").read_text())
        stats = [m for m in migrated["messages"] if m["msg_type"] == "stats"]
        self.assertEqual(len(stats), 1)
        self.assertNotIn("rx_short", stats[0]["fields"])  # the 0.6 body ends at log_dropped and stays so
        self.assertEqual(stats[0], next(m for m in recording["messages"] if m["msg_type"] == "stats"))

    def test_a_chain_from_0_5_records_both_steps(self):
        migrated, steps = migrate.migrate(self.recording, self.raw, "0.7")
        self.assertEqual((steps, migrated["migrated"]["from"]), (["0.5->0.6", "0.6->0.7"], "0.5"))

    def test_a_ready_of_another_version_is_refused_naming_the_message(self):
        self.at_06["messages"][0]["fields"]["proto_minor"] = 5
        with self.assertRaisesRegex(migrate.MigrationRefused, r"message 0: a ready reports protocol 0\.5, not 0\.6"):
            migrate.migrate(self.at_06, b"", "0.7")


class Step07To08(unittest.TestCase):
    def setUp(self):
        self.recording, self.raw = _load("expected_0_7.yaml")

    def test_the_output_is_byte_exact(self):
        with _fixed_tool():
            migrated, steps = migrate.migrate(self.recording, self.raw, "0.8")
        self.assertEqual(steps, ["0.7->0.8"])
        self.assertEqual(_dump(migrated), (FIXTURES / "expected_0_8.yaml").read_text())

    def test_only_the_ready_changes_and_it_validates(self):
        migrated, _ = migrate.migrate(self.recording, self.raw, "0.8")
        self.assertEqual((migrated["protocol"], migrated["header"]["proto"]), ("0.8", "0.8"))
        for before, after in zip(self.recording["messages"], migrated["messages"]):
            if before["msg_type"] == "ready":
                self.assertEqual(after["fields"]["proto_minor"], 8)
                self.assertNotEqual(before["hex"], after["hex"])
            else:
                self.assertEqual(before, after)
        self.assertEqual(session.hex_problems(migrated), [])
        jsonschema.validate(migrate.in_current_names(migrated), SCHEMA)

    def test_a_retired_param_is_refused_naming_the_message(self):
        for msg_type, key in (("set_params", "params"), ("params_ack", "applied")):
            for param in ({"id": "antenna", "value": "diversity"}, {"id": "fem_mode", "value": "auto"},
                          {"id": 5, "raw": "00"}):
                with self.subTest(msg_type=msg_type, param=param["id"]):
                    recording = copy.deepcopy(self.recording)
                    recording["messages"].append({"dir": "host_to_coproc", "host_ms": 9, "hex": "", "msg_type": msg_type,
                                                  "seq": 3, "fields": {key: [param]}})
                    index = len(recording["messages"]) - 1
                    with self.assertRaisesRegex(migrate.MigrationRefused, rf"message {index}: a {msg_type} carries"):
                        migrate.migrate(recording, self.raw, "0.8")

    def test_a_retired_capability_is_refused_in_the_ready_and_in_the_header(self):
        for name in migrate.RETIRED_IN_0_8_CAPS:
            with self.subTest(name, where="ready"):
                recording = copy.deepcopy(self.recording)
                radio = next(i["value"] for i in recording["messages"][0]["fields"]["info"] if i["id"] == "radio")
                radio["caps"][name] = True
                with self.assertRaisesRegex(migrate.MigrationRefused, rf"message 0: a radio descriptor sets .*{name}"):
                    migrate.migrate(recording, self.raw, "0.8")
            with self.subTest(name, where="header"):
                recording = copy.deepcopy(self.recording)
                recording["header"]["radios"][0]["caps"][name] = True
                with self.assertRaisesRegex(migrate.MigrationRefused, rf"header's radio 0 sets .*{name}"):
                    migrate.migrate(recording, self.raw, "0.8")

    def test_a_ready_of_another_version_is_refused_naming_the_message(self):
        self.recording["messages"][0]["fields"]["proto_minor"] = 6
        with self.assertRaisesRegex(migrate.MigrationRefused, r"message 0: a ready reports protocol 0\.6, not 0\.7"):
            migrate.migrate(self.recording, self.raw, "0.8")

    def test_a_chain_from_0_5_records_all_steps(self):
        recording, raw = _load("recording_0_5.yaml")
        migrated, steps = migrate.migrate(recording, raw, "0.8")
        self.assertEqual((steps, migrated["migrated"]["from"]), (["0.5->0.6", "0.6->0.7", "0.7->0.8"], "0.5"))


class Step08To09(unittest.TestCase):
    """0.9 renames and changes no byte but the version a `ready` reports."""

    def setUp(self):
        self.recording, self.raw = _load("expected_0_8.yaml")

    def test_the_output_is_byte_exact(self):
        with _fixed_tool():
            migrated, steps = migrate.migrate(self.recording, self.raw, "0.9")
        self.assertEqual(steps, ["0.8->0.9"])
        self.assertEqual(_dump(migrated), (FIXTURES / "expected_0_9.yaml").read_text())

    def test_every_message_keeps_its_bytes_except_the_version_a_ready_reports(self):
        migrated, _ = migrate.migrate(self.recording, self.raw, "0.9")
        self.assertEqual((migrated["protocol"], migrated["header"]["proto"]), ("0.9", "0.9"))
        for before, after in zip(self.recording["messages"], migrated["messages"]):
            if before["msg_type"] != "ready":
                self.assertEqual(before["hex"], after["hex"])
                continue
            was, now = bytes.fromhex(before["hex"]), bytes.fromhex(after["hex"])
            differing = [i for i, (x, y) in enumerate(zip(was, now)) if x != y]
            self.assertEqual((len(was), was[4], now[4]), (len(now), 8, 9))
            self.assertTrue(set(differing) <= {4, len(was) - 2, len(was) - 1}, "only proto_minor and the CRC move")
        self.assertEqual(session.hex_problems(migrated), [])
        jsonschema.validate(migrated, SCHEMA)

    def test_the_header_and_the_fields_take_their_new_names(self):
        migrated, _ = migrate.migrate(self.recording, self.raw, "0.9")
        header, ready = migrated["header"], migrated["messages"][0]["fields"]
        self.assertEqual((header["mcu"], "chip_id" in header), ("nrf52840", False))
        self.assertEqual((header["radios"][0]["max_payload_bytes"], header["radios"][0]["caps"]["at_time"]), (125, True))
        self.assertEqual((ready["mcu"], [i["id"] for i in ready["info"]][-2]), ("nrf52840", "event_queue_depth"))
        stats = next(m["fields"] for m in migrated["messages"] if m["msg_type"] == "stats")
        self.assertIn("rx_fcs_bad", stats)
        self.assertNotIn("rx_crc_err", stats)

    def test_every_renamed_message_field_and_code_encodes_to_the_bytes_it_had(self):
        # One message of each kind 0.9 renames, in its 0.8 names, next to the bytes 0.8.0 gave it (vectors.yaml of
        # bridle-v0.8.0), so the test does not rest on the table it checks.
        cases = [
            ("rx", {"radio": 0, "t_us": 1001, "freq_hz": 2450000000, "rssi_dbm": -67, "lqi": 200, "crc": "ok",
                    "payload": "01696f0a00fedcba1234560001031234"}, 5,
             "c10500e903000080080892bdc8011001696f0a00fedcba12345600010312340d51", "rx_frame"),
            ("frame_start", {"radio": 0, "t_us": 1000, "freq_hz": 2450000000, "stage": "sync"}, 3, None, "rx_start"),
            ("rx_abort", {"radio": 0, "t_us": 3003, "freq_hz": 2450000000, "reason": "aborted_for_tx"}, 8, None,
             "rx_abort"),
            ("error", {"cmd_seq": 4, "code": "busy", "detail": 0}, 9, None, "error"),
            ("error", {"cmd_seq": 4, "code": "param_range", "detail": 12}, 9, None, "error"),
            ("error", {"cmd_seq": 4, "code": "bad_length", "detail": 0}, 9, None, "error"),
            ("set_params", {"radio": 1, "params": [{"id": "rx_len", "value": 48}]}, 2, None, "set_params"),
            ("set_params", {"radio": 255, "params": [{"id": "event_mask", "value": {"frame_start": True,
                                                                                    "crc_error_rx": True}}]},
             2, None, "set_params"),
            ("tx", {"radio": 0, "freq_hz": 2450000000, "then_rx": True, "t_main_us": 123456789,
                    "strobe": {"count": 8, "period_ns": 1000000, "main_gap_ns": 1036000, "counter_offset": 1,
                               "counter_width": 2, "counter_unit_ns": 1000000, "counter_adjust": 0,
                               "template": "000000"}, "payload": "01696f00"}, 12, None, "tx"),
        ]
        for old_type, old_fields, seq, recorded, new_type in cases:
            with self.subTest(old_type=old_type, fields=old_fields):
                got_type, got_fields = migrate.rename_message_0_9(old_type, old_fields)
                self.assertEqual(got_type, new_type)
                decoded = bridle.frame(bridle.MSG_TYPE[got_type], seq, bridle.encode_body(got_type, got_fields))[0]
                if recorded:
                    self.assertEqual(decoded.hex(), recorded)
                name, _, back = bridle.decode_message(decoded)
                self.assertEqual((name, back), (got_type, got_fields))

    def test_a_message_that_is_not_its_recorded_bytes_is_refused_naming_it(self):
        stats = next(i for i, m in enumerate(self.recording["messages"]) if m["msg_type"] == "stats")
        self.recording["messages"][stats]["fields"]["rx_ok"] += 1
        with self.assertRaisesRegex(migrate.MigrationRefused, f"message {stats}: the stats does not encode"):
            migrate.migrate(self.recording, self.raw, "0.9")

    def test_a_field_the_step_cannot_name_is_refused_naming_the_message(self):
        # A field 0.8 did not have, a field missing and a value 0.8 did not define: each is a recording the step
        # cannot rename exactly, so it refuses instead of writing one that fails `bridle-session validate`.
        stats = next(i for i, m in enumerate(self.recording["messages"]) if m["msg_type"] == "stats")
        for change in (lambda f: f.update(bogus=1), lambda f: f.pop("uptime_ms"), lambda f: f.update(rx_ok=-1)):
            recording = copy.deepcopy(self.recording)
            change(recording["messages"][stats]["fields"])
            with self.subTest(fields=recording["messages"][stats]["fields"]), \
                    self.assertRaisesRegex(migrate.MigrationRefused, f"message {stats}: the stats does not encode"):
                migrate.migrate(recording, self.raw, "0.9")
        recording = copy.deepcopy(self.recording)
        del recording["messages"][0]["fields"]["chip_id"]
        with self.assertRaisesRegex(migrate.MigrationRefused, "message 0: the ready does not encode"):
            migrate.migrate(recording, self.raw, "0.9")

    def test_a_named_message_whose_hex_does_not_decode_or_is_missing_is_refused_naming_it(self):
        stats = next(i for i, m in enumerate(self.recording["messages"]) if m["msg_type"] == "stats")
        for change in (lambda m: m.update(hex=m["hex"][:-4] + "0000"), lambda m: m.update(hex="zz"),
                       lambda m: m.pop("hex")):
            recording = copy.deepcopy(self.recording)
            change(recording["messages"][stats])
            with self.subTest(hex=recording["messages"][stats].get("hex")), \
                    self.assertRaisesRegex(migrate.MigrationRefused, f"message {stats}: the stats does not encode"):
                migrate.migrate(recording, self.raw, "0.9")

    def test_a_command_kept_by_its_type_number_passes_through_with_its_bytes(self):
        # An `rx_on` two bytes short, as from_log keeps it: by its type number, without fields (SPECIFICATION.md §12.1).
        body = bridle.encode_body("rx_on", {"radio": 0, "freq_hz": 2450000000})[:-2]
        short = bridle.frame(bridle.MSG_TYPE["rx_on"], 77, body)[0]
        recording = copy.deepcopy(self.recording)
        recording["messages"].append({"dir": "host_to_coproc", "host_ms": 1, "hex": short.hex(),
                                      "msg_type": bridle.MSG_TYPE["rx_on"], "seq": 77, "fields": {}})
        migrated, _ = migrate.migrate(recording, self.raw, "0.9")
        self.assertEqual(migrated["messages"][-1], recording["messages"][-1])
        self.assertEqual(session.hex_problems(migrated), [])

    def test_every_renamed_message_survives_the_step_with_its_bytes(self):
        # The fixture holds no reception event, `tx`, `error` or `set_params`: these are added in their 0.8 names
        # with the bytes 0.9 gives their renamed fields (the same bytes, test_every_renamed_message_field_and_code_...).
        added = [("coproc_to_host", "frame_start", {"radio": 0, "t_us": 1000, "freq_hz": 2450000000, "stage": "sync"}),
                 ("coproc_to_host", "rx", {"radio": 0, "t_us": 1001, "freq_hz": 2450000000, "rssi_dbm": -67, "lqi": 200,
                                           "crc": "ok", "payload": "01696f0a00fedcba1234560001031234"}),
                 ("coproc_to_host", "rx_abort", {"radio": 0, "t_us": 3003, "freq_hz": 2450000000,
                                                 "reason": "aborted_for_tx"}),
                 ("coproc_to_host", "error", {"cmd_seq": 4, "code": "param_range", "detail": 12})]
        recording = copy.deepcopy(self.recording)
        for seq, (direction, msg_type, fields) in enumerate(added, start=201):
            new_type, new_fields = migrate.rename_message_0_9(msg_type, fields)
            decoded = bridle.frame(bridle.MSG_TYPE[new_type], seq, bridle.encode_body(new_type, new_fields))[0]
            recording["messages"].append({"dir": direction, "hex": decoded.hex(), "msg_type": msg_type, "seq": seq,
                                          "fields": copy.deepcopy(fields)})
        migrated, _ = migrate.migrate(recording, self.raw, "0.9")
        tail = migrated["messages"][-len(added):]
        self.assertEqual([m["msg_type"] for m in tail], ["rx_start", "rx_frame", "rx_abort", "error"])
        self.assertEqual([m["hex"] for m in tail], [m["hex"] for m in recording["messages"][-len(added):]])
        self.assertEqual((tail[1]["fields"]["t_sync_us"], tail[1]["fields"]["fcs"], tail[2]["fields"]["reason"],
                          tail[3]["fields"]["code"]), (1001, "ok", "tx_started", "out_of_range"))
        self.assertEqual(session.hex_problems(migrated), [])

    def test_a_ready_of_another_version_is_refused_naming_the_message(self):
        migrate.set_ready_minor(self.recording["messages"][0], 7)
        with self.assertRaisesRegex(migrate.MigrationRefused, "message 0: a ready reports protocol 0.7, not 0.8"):
            migrate.migrate(self.recording, self.raw, "0.9")

    def test_an_older_recording_is_checked_in_its_own_names_without_being_migrated(self):
        self.assertEqual(session.hex_problems(self.recording), [])
        named = migrate.in_current_names(self.recording)
        self.assertEqual((named["protocol"], named["header"]["mcu"]), ("0.8", "nrf52840"))
        self.assertIn("chip_id", self.recording["header"], "the recording itself is not changed")
        current, _ = migrate.migrate(self.recording, self.raw)
        self.assertIs(migrate.in_current_names(current), current)


class Step09To010(unittest.TestCase):
    """0.10 adds `strobe_min_gap_us` to the radio descriptor: a 0.9 co-processor stated none, which is 0."""

    def setUp(self):
        self.recording, self.raw = _load("expected_0_9.yaml")

    def test_the_output_is_byte_exact(self):
        with _fixed_tool():
            migrated, steps = migrate.migrate(self.recording, self.raw, "0.10")
        self.assertEqual(steps, ["0.9->0.10"])
        self.assertEqual(_dump(migrated), (FIXTURES / "expected_0_10.yaml").read_text())

    def test_each_radio_gains_a_gap_of_zero_and_each_ready_the_new_version_and_bytes(self):
        migrated, _ = migrate.migrate(self.recording, self.raw, "0.10")
        self.assertEqual((migrated["protocol"], migrated["header"]["proto"]), ("0.10", "0.10"))
        self.assertTrue(all(r["strobe_min_gap_us"] == 0 for r in migrated["header"]["radios"]))
        readies = 0
        for before, after in zip(self.recording["messages"], migrated["messages"]):
            if before["msg_type"] != "ready":
                self.assertEqual(before, after)
                continue
            readies += 1
            self.assertEqual(after["fields"]["proto_minor"], 10)
            radios = [i["value"] for i in after["fields"]["info"] if i["id"] == "radio"]
            self.assertTrue(radios and all(r["strobe_min_gap_us"] == 0 for r in radios))
            self.assertEqual(len(bytes.fromhex(after["hex"])), len(bytes.fromhex(before["hex"])) + 2 * len(radios))
        self.assertGreater(readies, 0)
        self.assertEqual(session.hex_problems(migrated), [])
        jsonschema.validate(migrated, SCHEMA)

    def test_a_ready_of_another_version_is_refused_naming_the_message(self):
        migrate.set_ready_minor(self.recording["messages"][0], 8)
        with self.assertRaisesRegex(migrate.MigrationRefused, r"message 0: a ready reports protocol 0\.8, not 0\.9"):
            migrate.migrate(self.recording, self.raw, "0.10")

    def test_an_older_recording_is_read_with_its_descriptors_in_the_current_layout(self):
        lifted = migrate.in_current_names(self.recording)
        self.assertEqual(session.hex_problems(self.recording), [])
        self.assertTrue(all("strobe_min_gap_us" in r for r in lifted["header"]["radios"]))
        self.assertNotIn("strobe_min_gap_us", self.recording["header"]["radios"][0], "the recording itself is not changed")



class Step010To011(unittest.TestCase):
    """0.11 adds the loader (`enter_loader`, `loader_entry`, the update messages): an application's recording keeps its
    layout, and only the version a `ready` reports moves."""

    def setUp(self):
        self.recording, self.raw = _load("expected_0_10.yaml")

    def test_the_output_is_byte_exact(self):
        with _fixed_tool():
            migrated, steps = migrate.migrate(self.recording, self.raw, "0.11")
        self.assertEqual(steps, ["0.10->0.11"])
        self.assertEqual(_dump(migrated), (FIXTURES / "expected_0_11.yaml").read_text())

    def test_each_ready_reports_the_new_version_and_nothing_else_changes(self):
        migrated, _ = migrate.migrate(self.recording, self.raw, "0.11")
        self.assertEqual((migrated["protocol"], migrated["header"]["proto"]), ("0.11", "0.11"))
        readies = 0
        for before, after in zip(self.recording["messages"], migrated["messages"]):
            if before["msg_type"] != "ready":
                self.assertEqual(before, after)
                continue
            readies += 1
            self.assertEqual(after["fields"]["proto_minor"], 11)
            self.assertEqual({k: v for k, v in after["fields"].items() if k != "proto_minor"},
                             {k: v for k, v in before["fields"].items() if k != "proto_minor"})
            self.assertEqual(len(after["hex"]), len(before["hex"]))
        self.assertGreater(readies, 0)
        self.assertEqual(session.hex_problems(migrated), [])
        jsonschema.validate(migrated, SCHEMA)

    def test_a_ready_of_another_version_is_refused_naming_the_message(self):
        migrate.set_ready_minor(self.recording["messages"][0], 8)
        with self.assertRaisesRegex(migrate.MigrationRefused, r"message 0: a ready reports protocol 0\.8, not 0\.10"):
            migrate.migrate(self.recording, self.raw, "0.11")

    def test_a_message_in_the_loaders_block_is_refused_naming_it(self):
        self.recording["messages"].append({"msg_type": bridle.LOADER_BLOCK[0], "seq": 1, "dir": "host_to_coproc",
                                           "host_ms": 1, "hex": "7001"})
        index = len(self.recording["messages"]) - 1
        with self.assertRaisesRegex(migrate.MigrationRefused, rf"message {index}: type 0x70 is enter_loader in 0\.11"):
            migrate.migrate(self.recording, self.raw, "0.11")

    def test_a_type_that_stays_undefined_is_carried_over(self):
        # Check C9 sends the top of the command range, 0x7F, which lies in the loader's block and stays undefined.
        top = bridle.RANGES["command"][1]
        self.recording["messages"].append({"msg_type": top, "seq": 1, "dir": "host_to_coproc", "host_ms": 1,
                                           "hex": f"{top:02x}01"})
        migrated, _ = migrate.migrate(self.recording, self.raw, "0.11")
        self.assertEqual(migrated["messages"][-1]["msg_type"], top)

    def test_a_chain_from_0_5_records_every_step_to_the_current_version(self):
        recording, raw = _load("recording_0_5.yaml")
        migrated, steps = migrate.migrate(recording, raw)
        self.assertEqual(steps[-3:], ["0.9->0.10", "0.10->0.11", "0.11->0.12"])
        self.assertEqual(session.hex_problems(migrated), [])


class Step011To012(unittest.TestCase):
    """0.12 puts a `0x00` in front of every link frame, which a recording of decoded messages does not hold: only the
    version an application's `ready` reports moves, and a loader's `ready` keeps its bytes."""

    def setUp(self):
        self.recording, self.raw = _load("expected_0_11.yaml")

    def test_the_output_is_byte_exact(self):
        with _fixed_tool():
            migrated, steps = migrate.migrate(self.recording, self.raw, "0.12")
        self.assertEqual(steps, ["0.11->0.12"])
        self.assertEqual(_dump(migrated), (FIXTURES / "expected_0_12.yaml").read_text())

    def test_each_ready_reports_the_new_version_and_nothing_else_changes(self):
        migrated, _ = migrate.migrate(self.recording, self.raw, "0.12")
        self.assertEqual((migrated["protocol"], migrated["header"]["proto"]), ("0.12", "0.12"))
        readies = 0
        for before, after in zip(self.recording["messages"], migrated["messages"]):
            if before["msg_type"] != "ready":
                self.assertEqual(before, after)
                continue
            readies += 1
            self.assertEqual(after["fields"]["proto_minor"], 12)
            self.assertEqual({k: v for k, v in after["fields"].items() if k != "proto_minor"},
                             {k: v for k, v in before["fields"].items() if k != "proto_minor"})
        self.assertGreater(readies, 0)
        self.assertEqual(session.hex_problems(migrated), [])
        jsonschema.validate(migrated, SCHEMA)

    def test_a_loaders_ready_keeps_its_bytes(self):
        fields = {"cmd_seq": 0, "proto_major": bridle.LOADER_PROTO_MAJOR, "proto_minor": 1, "info": []}
        decoded, _ = bridle.frame(bridle.MSG_TYPE["ready"], 0, bridle.encode_body("ready", fields))
        loader_ready = {"msg_type": "ready", "seq": 0, "dir": "coproc_to_host", "host_ms": 1, "hex": decoded.hex(),
                        "fields": fields}
        self.recording["messages"].append(loader_ready)
        migrated, _ = migrate.migrate(self.recording, self.raw, "0.12")
        self.assertEqual(migrated["messages"][-1], loader_ready)

    def test_a_ready_of_another_version_is_refused_naming_the_message(self):
        migrate.set_ready_minor(self.recording["messages"][0], 10)
        with self.assertRaisesRegex(migrate.MigrationRefused, r"message 0: a ready reports protocol 0\.10, not 0\.11"):
            migrate.migrate(self.recording, self.raw, "0.12")


class ReleaseNotes(unittest.TestCase):
    def test_the_rename_table_is_complete_and_the_notes_of_a_renaming_release_carry_it(self):
        table = migrate.renames_markdown(migrate.RENAMES_0_9)
        if bridle.KSY["meta"].get("-names-only"):  # only the notes of a release that renamed carry the table
            notes = (bridle.KSY_PATH.parent / "release" / "NOTES.md").read_text()
            self.assertIn(table, notes, "release/NOTES.md lags RENAMES_0_9: write the table of renames_markdown() into it")
        for old, new in (("rx.t_us", "rx_frame.t_sync_us"), ("error_code: busy", "error_code: radio_busy"),
                         ("C20", "Q10"), ("-turnaround-us", "-then-rx-turnaround-us"), ("TX_START_CCA_US", "TX_CCA_LATENCY_US"),
                         ("bridle_enums.h", "bridle_protocol.h"), ("rx_crc_ok", "rx_frame_fcs_ok")):
            self.assertIn(f"| `{old}` | `{new}` |", table)
        self.assertNotIn("| `C1` | `C1` |", table, "a check that keeps its id is not a rename")


class Chaining(unittest.TestCase):
    """A registry of two test-only steps; the real registry is not touched."""

    def setUp(self):
        self.registry: dict = {}
        self.log: list[str] = []

        @migrate.step("0.5", "0.6", self.registry)
        def first(recording):
            self.log.append("0.5->0.6")
            recording["header"]["board"] = "after-first"

        @migrate.step("0.6", "0.7", self.registry)
        def second(recording):
            self.log.append("0.6->0.7")
            recording["header"]["board"] += "+second"

        self.recording, self.raw = _load("recording_0_5.yaml")

    def test_the_steps_run_in_order(self):
        migrated, steps = migrate.migrate(self.recording, self.raw, "0.7", self.registry)
        self.assertEqual((steps, self.log), (["0.5->0.6", "0.6->0.7"], ["0.5->0.6", "0.6->0.7"]))
        self.assertEqual(migrated["header"]["board"], "after-first+second")
        self.assertEqual((migrated["protocol"], migrated["migrated"]["from"]), ("0.7", "0.5"))

    def test_a_target_in_the_middle_stops_there(self):
        migrated, steps = migrate.migrate(self.recording, self.raw, "0.6", self.registry)
        self.assertEqual((steps, migrated["protocol"]), (["0.5->0.6"], "0.6"))

    def test_migrating_again_appends_the_step_and_keeps_the_origin(self):
        once, _ = migrate.migrate(self.recording, self.raw, "0.6", self.registry)
        twice, steps = migrate.migrate(once, _dump(once).encode(), "0.7", self.registry)
        self.assertEqual(steps, ["0.6->0.7"])
        self.assertEqual(twice["migrated"]["steps"], ["0.5->0.6", "0.6->0.7"])
        self.assertEqual(twice["migrated"]["from"], "0.5")
        self.assertEqual(twice["migrated"]["original_sha256"], once["migrated"]["original_sha256"])

    def test_a_gap_in_the_registry_is_refused(self):
        with self.assertRaisesRegex(migrate.MigrationRefused, "no migration step from 0.7 towards 0.8"):
            migrate.migrate(self.recording, self.raw, "0.8", self.registry)

    def test_a_malformed_target_is_refused(self):
        with self.assertRaisesRegex(migrate.MigrationRefused, "not major.minor"):
            migrate.migrate(self.recording, self.raw, "0.x", self.registry)

    def test_a_step_that_refuses_names_its_message_and_nothing_is_written(self):
        @migrate.step("0.6", "0.8", self.registry)
        def refuses(recording):
            raise migrate.MigrationRefused("message 3: a message the 0.8 layout cannot hold")

        self.registry.pop(("0.6", "0.7"))
        with self.assertRaisesRegex(migrate.MigrationRefused, "message 3"):
            migrate.migrate(self.recording, self.raw, "0.8", self.registry)


class Schema(unittest.TestCase):
    def setUp(self):
        recording, raw = _load("recording_0_5.yaml")
        self.migrated, _ = migrate.migrate(recording, raw, "0.6")

    def test_a_migrated_recording_validates(self):
        jsonschema.validate(migrate.in_current_names(self.migrated), SCHEMA)

    def test_a_malformed_version_or_step_or_hash_is_rejected(self):
        for key, bad in (("from", "0.five"), ("from", "5"), ("steps", ["0.5-0.6"]), ("steps", []),
                         ("original_sha256", "abc"), ("tool", 6)):
            with self.subTest(key=key, bad=bad):
                broken = copy.deepcopy(self.migrated)
                broken["migrated"][key] = bad
                with self.assertRaises(jsonschema.ValidationError):
                    jsonschema.validate(broken, SCHEMA)

    def test_an_extra_key_or_a_missing_key_is_rejected(self):
        for change in (lambda b: b.update(extra=1), lambda b: b.pop("steps")):
            broken = copy.deepcopy(self.migrated)
            change(broken["migrated"])
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(broken, SCHEMA)


class CommandLine(unittest.TestCase):
    def _main(self, *argv) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = session.main(["session.py", *map(str, argv)])
        return code, out.getvalue()

    def test_migrate_writes_the_file_validates_it_and_is_a_no_op_the_second_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rec.yaml"
            path.write_bytes((FIXTURES / "recording_0_5.yaml").read_bytes())
            code, text = self._main("migrate", path)
            self.assertEqual(code, 0, text)
            self.assertIn("migrated 0.5->0.6", text)
            self.assertEqual(session.load(path)["migrated"]["from"], "0.5")
            self.assertEqual(self._main("validate", path)[0], 0)
            before = path.read_bytes()
            code, text = self._main("migrate", path)
            self.assertEqual(code, 0)
            self.assertIn("already at protocol", text)
            self.assertEqual(path.read_bytes(), before)

    def test_output_goes_to_another_file_and_the_input_stays(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.yaml"
            original = (FIXTURES / "recording_0_5.yaml").read_bytes()
            self.assertEqual(self._main("migrate", FIXTURES / "recording_0_5.yaml", "-o", out)[0], 0)
            self.assertEqual((FIXTURES / "recording_0_5.yaml").read_bytes(), original)
            self.assertEqual(session.load(out)["protocol"], bridle.PROTO_VERSION)

    def test_a_recording_a_step_refuses_exits_one_and_says_why(self):
        with tempfile.TemporaryDirectory() as tmp:
            recording, _ = _load("recording_0_5.yaml")
            migrate.set_ready_minor(recording["messages"][0], 4)  # a valid recording of another version in a 0.5 file
            path = Path(tmp) / "bad.yaml"
            path.write_text(_dump(recording))
            before = path.read_bytes()
            code, text = self._main("migrate", path)
            self.assertEqual(code, 1)
            self.assertIn("refused: message 0", text)
            self.assertEqual(path.read_bytes(), before, "a refused recording is left as it was")

    def test_a_recording_whose_hex_does_not_match_is_not_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            recording, _ = _load("recording_0_5.yaml")
            recording["messages"][1]["hex"] = recording["messages"][1]["hex"][:-2] + "00"
            path = Path(tmp) / "broken.yaml"
            path.write_text(_dump(recording))
            code, text = self._main("migrate", path)
            self.assertEqual(code, 1)
            self.assertIn("does not validate", text)


if __name__ == "__main__":
    unittest.main()
