"""Tests for tools/names_guard.py: a rename passes, anything else is named."""

import contextlib
import copy
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

HERE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(HERE / "tools"))
sys.path.insert(0, str(HERE / "python"))

import names_guard  # noqa: E402
from bridle import bridle, migrate  # noqa: E402

TABLE = migrate.RENAMES_0_9
RENAME = migrate.rename_message_0_9

class _AsNamesOnly:
    """`yaml` for a guard run on a tree that does not claim to be names only (the tree is past 0.9): every `.ksy` it
    loads says it is protocol 0.9, a renaming of 0.8, so the guard runs its comparisons and reports what differs."""

    @staticmethod
    def safe_load(text):
        data = yaml.safe_load(text)
        if isinstance(data, dict) and "-protocol-version" in data.get("meta", {}):
            data["meta"].update({"-protocol-version": "0.9", "-migration-from": "0.8", "-names-only": True})
        return data


OLD_KSY = {
    "meta": {"id": "bridle", "-protocol-version": "0.8", "-migration-from": "0.7"},
    "seq": [{"id": "msg_type", "type": "u1", "enum": "msg_type"},
            {"id": "body", "type": {"switch-on": "msg_type", "cases": {"msg_type::rx": "rx", "msg_type::tx": "tx"}}}],
    "types": {
        "rx": {"seq": [{"id": "t_us", "type": "u4", "doc": "old words"}, {"id": "crc", "type": "u1", "enum": "crc_state"}]},
        "tx": {"seq": [{"id": "at_time", "type": "b1"}, {"id": "t_main_us", "type": "u4", "if": "at_time"},
                       {"id": "strobe", "type": "strobe"}]},
        "strobe": {"seq": [{"id": "len_template", "type": "u1"}, {"id": "template", "size": "len_template"}]},
    },
    "enums": {
        "msg_type": {0xC1: {"id": "rx", "doc": "a frame"}, 0x06: {"id": "tx", "-replies": ["tx_done"]}},
        "crc_state": {0: "not_checked", 1: "ok"},
        "error_code": {4: {"id": "busy", "doc": "x"}},
        "phy_profile": {0: {"id": "ieee802154_oqpsk_250k", "-crc": "Radio FCS", "-turnaround-us": 300,
                            "-events": ["frame_start.sync", "rx.ok"]}},
    },
}


def renamed_by_hand() -> dict:
    """OLD_KSY as 0.9 names it, written out, so the test does not trust the function it checks."""
    return {
        "meta": {"id": "bridle", "-protocol-version": "0.9", "-migration-from": "0.8", "-names-only": True},
        "seq": [{"id": "msg_type", "type": "u1", "enum": "msg_type"},
                {"id": "body", "type": {"switch-on": "msg_type",
                                        "cases": {"msg_type::rx_frame": "rx_frame", "msg_type::tx": "tx"}}}],
        "types": {
            "rx_frame": {"seq": [{"id": "t_sync_us", "type": "u4", "doc": "new words"},
                                 {"id": "fcs", "type": "u1", "enum": "fcs_state"}]},
            "tx": {"seq": [{"id": "at_time", "type": "b1"}, {"id": "t_main_start_us", "type": "u4", "if": "at_time"},
                           {"id": "strobe", "type": "strobe"}]},
            "strobe": {"seq": [{"id": "len_frame_template", "type": "u1"},
                               {"id": "frame_template", "size": "len_frame_template"}]},
        },
        "enums": {
            "msg_type": {0xC1: {"id": "rx_frame", "doc": "a received frame"}, 0x06: {"id": "tx", "-replies": ["tx_done"]}},
            "fcs_state": {0: "not_checked", 1: "ok"},
            "error_code": {4: {"id": "radio_busy", "doc": "y"}},
            "phy_profile": {0: {"id": "ieee802154_oqpsk_250k", "-fcs": "Radio FCS", "-then-rx-turnaround-us": 300,
                                "-events": ["rx_start.sync", "rx_frame.ok"]}},
        },
    }


class Ksy(unittest.TestCase):
    def test_a_rename_with_new_words_is_no_difference(self):
        self.assertEqual(names_guard.ksy_differences(OLD_KSY, renamed_by_hand(), TABLE), [])

    def test_a_changed_width_is_named(self):
        new = renamed_by_hand()
        new["types"]["rx_frame"]["seq"][0]["type"] = "u2"
        self.assertEqual(names_guard.ksy_differences(OLD_KSY, new, TABLE),
                         ["bridle.ksy: `types.rx_frame` differs in more than its names"])

    def test_a_moved_enum_value_and_a_changed_bound_are_named(self):
        new = renamed_by_hand()
        new["enums"]["error_code"] = {5: {"id": "radio_busy"}}
        new["enums"]["phy_profile"][0]["-then-rx-turnaround-us"] = 301
        self.assertEqual(names_guard.ksy_differences(OLD_KSY, new, TABLE),
                         ["bridle.ksy: `enums.error_code` differs in more than its names",
                          "bridle.ksy: `enums.phy_profile` differs in more than its names"])

    def test_a_value_that_gained_a_description_is_no_difference(self):
        """`0: {id: not_checked, doc: ...}` and `0: not_checked` are one entry."""
        new = renamed_by_hand()
        new["enums"]["fcs_state"][0] = {"id": "not_checked", "doc": "the profile has no radio FCS"}
        self.assertEqual(names_guard.ksy_differences(OLD_KSY, new, TABLE), [])

    def test_a_described_value_with_a_new_name_is_named(self):
        new = renamed_by_hand()
        new["enums"]["fcs_state"][0] = {"id": "unchecked", "doc": "the profile has no radio FCS"}
        self.assertEqual(names_guard.ksy_differences(OLD_KSY, new, TABLE),
                         ["bridle.ksy: `enums.fcs_state` differs in more than its names"])

    def test_a_field_that_keeps_its_old_name_is_named(self):
        new = renamed_by_hand()
        new["types"]["strobe"]["seq"][1]["id"] = "template"
        self.assertEqual(names_guard.ksy_differences(OLD_KSY, new, TABLE),
                         ["bridle.ksy: `types.strobe` differs in more than its names"])


def _vector(name: str, msg: str, fields: dict, minor: int = 8) -> dict:
    decoded, wire = bridle.frame(bridle.MSG_TYPE[RENAME(msg, {})[0]], 5, bridle.encode_body(*RENAME(msg, fields)))
    return {"name": name, "direction": "coproc_to_host", "valid": True, "msg_type": msg, "seq": 5, "fields": fields,
            "decoded_hex": decoded.hex(), "wire_hex": wire.hex()}


OLD_RX = {"radio": 0, "t_us": 1001, "freq_hz": 2450000000, "rssi_dbm": -67, "lqi": 200, "crc": "ok", "payload": "0102"}


class Vectors(unittest.TestCase):
    def setUp(self):
        self.old = {"vectors": [_vector("rx_crc_ok", "rx", OLD_RX)]}
        self.new = {"vectors": [{**_vector("x", "rx", OLD_RX), "name": "rx_frame_fcs_ok", "msg_type": "rx_frame",
                                 "fields": RENAME("rx", OLD_RX)[1]}]}

    def differences(self):
        return names_guard.vector_differences(self.old, self.new, TABLE, RENAME, 9)

    def test_a_renamed_vector_with_the_same_bytes_is_no_difference(self):
        self.assertEqual(self.differences(), [])

    def test_a_changed_byte_is_named(self):
        self.new["vectors"][0]["decoded_hex"] = "00" + self.new["vectors"][0]["decoded_hex"][2:]
        self.assertEqual(self.differences(), ["vectors.yaml: rx_frame_fcs_ok differs in more than its names (decoded_hex)"])

    def test_a_changed_value_is_named(self):
        self.new["vectors"][0]["fields"]["lqi"] = 201
        self.assertEqual(self.differences(), ["vectors.yaml: rx_frame_fcs_ok differs in more than its names (fields)"])

    def test_a_missing_and_an_added_vector_are_named(self):
        self.new["vectors"][0]["name"] = "something_else"
        self.assertEqual(self.differences(), ["vectors.yaml: rx_crc_ok has no counterpart rx_frame_fcs_ok",
                                              "vectors.yaml: something_else is new"])

    def test_the_version_a_ready_reports_is_the_one_byte_that_may_differ(self):
        ready = next(copy.deepcopy(v[4]) for v in bridle.POSITIVE if v[0] == "ready_nrf52840_boot")
        ready["proto_minor"] = 9  # the guard compares the release it checks (0.9), whatever version the tree is at
        decoded9, wire9 = bridle.frame(bridle.MSG_TYPE["ready"], 5, bridle.encode_body("ready", ready))
        new = {"name": "ready_x", "direction": "coproc_to_host", "valid": True, "msg_type": "ready", "seq": 5,
               "fields": ready, "decoded_hex": decoded9.hex(), "wire_hex": wire9.hex()}
        carrier = {"hex": decoded9.hex(), "fields": copy.deepcopy(ready)}
        migrate.set_ready_minor(carrier, 8)
        old = {**new, "fields": carrier["fields"], "decoded_hex": carrier["hex"],
               "wire_hex": (bridle.cobs_encode(bytes.fromhex(carrier["hex"])) + b"\x00").hex()}
        self.assertEqual(names_guard.vector_differences({"vectors": [old]}, {"vectors": [new]}, TABLE, RENAME, 9), [])
        new["fields"] = {**ready, "proto_major": 1}
        self.assertEqual(names_guard.vector_differences({"vectors": [old]}, {"vectors": [new]}, TABLE, RENAME, 9),
                         ["vectors.yaml: ready_x differs in more than its names (fields)"])


class Scenarios(unittest.TestCase):
    OLD = {"scenarios": [{"name": "newer_rx_on_replaces_a_pending_retune", "covers": ["C7"], "description": "old",
                          "steps": [{"t_us": 5, "expect": {"msg_type": "rx", "fields": {"radio": 0, "crc": "ok"}}},
                                    {"t_us": 9, "expect": {"msg_type": "error", "fields": {"cmd_seq": 2, "code": "busy"}}}]}]}

    def new(self):
        return {"scenarios": [{"name": "newer_rx_on_replaces_a_waiting_retune", "covers": ["Q6"], "description": "new",
                               "steps": [{"t_us": 5, "expect": {"msg_type": "rx_frame", "fields": {"radio": 0, "fcs": "ok"}}},
                                         {"t_us": 9, "expect": {"msg_type": "error",
                                                                "fields": {"cmd_seq": 2, "code": "radio_busy"}}}]}]}

    def test_renamed_messages_fields_codes_and_checks_are_no_difference(self):
        self.assertEqual(names_guard.scenario_differences(self.OLD, self.new(), TABLE, RENAME), [])

    def test_a_moved_step_is_named(self):
        new = self.new()
        new["scenarios"][0]["steps"][0]["t_us"] = 6
        self.assertEqual(names_guard.scenario_differences(self.OLD, new, TABLE, RENAME),
                         ["scenarios.yaml: newer_rx_on_replaces_a_waiting_retune differs in more than its names"])


class Checks(unittest.TestCase):
    OLD = {"checks": [{"id": "C8", "group": "common", "independent_confirmation": False},
                      {"id": "C2", "group": "ieee802154_oqpsk_250k", "independent_confirmation": True}]}

    def test_renumbered_checks_are_no_difference_and_a_changed_group_is(self):
        new = {"checks": [{"id": "C2", "group": "common", "independent_confirmation": False},
                          {"id": "Q1", "group": "ieee802154_oqpsk_250k", "independent_confirmation": True}]}
        self.assertEqual(names_guard.check_differences(self.OLD, new, TABLE), [])
        new["checks"][1]["group"] = "common"
        self.assertEqual(names_guard.check_differences(self.OLD, new, TABLE),
                         ["conformance.yaml: the checks differ in more than their ids"])


class Headers(unittest.TestCase):
    """The headers a C++ consumer compiles: 0.8's lines (comments stripped) against the tree's."""

    OLD = {"protocol": ["static constexpr uint8_t PROTO_MINOR = 8;", "static constexpr uint32_t TURNAROUND_US = 300;",
                        "static constexpr uint32_t TX_START_US = 1000;", "static constexpr uint32_t RX_START_US = 3000;",
                        "static constexpr size_t RX_BODY_FIXED_BYTES = 13;", "enum class CrcState : uint8_t {",
                        "  RX = 0xC1,", "  RX_ABORT = 0xC2,", "  BUSY = 0x04,", "  CHANNEL_BUSY = 0x06,"],
           "scenarios": ['    {"newer_rx_on_replaces_a_pending_retune", SCENARIO_10_HOST, 2, SCENARIO_10_EVENTS, 4},',
                         "    0xC1, 0x00, 0x05,"]}

    def new(self):
        return {"protocol": ["static constexpr uint8_t PROTO_MINOR = 9;",
                             "static constexpr uint32_t THEN_RX_TURNAROUND_US = 300;",
                             "static constexpr uint32_t TX_LATENCY_US = 1000;",
                             "static constexpr uint32_t RX_ON_LATENCY_US = 3000;",
                             "static constexpr size_t RX_FRAME_BODY_FIXED_BYTES = 13;", "enum class FcsState : uint8_t {",
                             "  RX_FRAME = 0xC1,", "  RX_ABORT = 0xC2,", "  RADIO_BUSY = 0x04,", "  CHANNEL_BUSY = 0x06,"],
                "scenarios": ['    {"newer_rx_on_replaces_a_waiting_retune", SCENARIO_10_HOST, 2, SCENARIO_10_EVENTS, 4},',
                              "    0xC1, 0x00, 0x05,"]}

    def differences(self, new):
        return names_guard.header_differences(self.OLD, new, TABLE, 8, 9)

    def test_renamed_identifiers_and_the_new_minor_are_no_difference(self):
        self.assertEqual(self.differences(self.new()), [])

    def test_two_renamed_constants_whose_values_swapped_are_named(self):
        new = self.new()
        new["protocol"][2], new["protocol"][3] = ("static constexpr uint32_t TX_LATENCY_US = 3000;",
                                                  "static constexpr uint32_t RX_ON_LATENCY_US = 1000;")
        self.assertEqual(len(self.differences(new)), 1)
        self.assertIn("bridle_protocol.h differs in more than its names", self.differences(new)[0])

    def test_a_changed_byte_of_a_scenario_event_is_named(self):
        new = self.new()
        new["scenarios"][1] = "    0xC1, 0x00, 0x06,"
        self.assertEqual(len(self.differences(new)), 1)
        self.assertIn("bridle_scenarios.h differs in more than its names", self.differences(new)[0])

    def test_an_old_name_left_in_the_tree_is_named(self):
        new = self.new()
        new["protocol"][8] = "  BUSY = 0x04,"
        self.assertEqual(len(self.differences(new)), 1)

    def test_a_rename_is_applied_once_and_never_chained(self):
        # `frame_start` becomes `rx_start` and the constant `RX_START_US` becomes `RX_ON_LATENCY_US`: neither may run
        # into the other.
        renames = names_guard.header_renames(TABLE)
        self.assertEqual(names_guard._renamed_line("FRAME_START = 0xC0, RX_START_US = 1", renames),
                         "RX_START = 0xC0, RX_ON_LATENCY_US = 1")

    def test_a_table_that_renames_one_spelling_two_ways_is_refused(self):
        table = copy.deepcopy(TABLE)
        table["fields"]["stats"] = {"rx_crc_err": "rx_fcs_errors"}
        with self.assertRaisesRegex(ValueError, "RX_CRC_ERR"):
            names_guard.header_renames({**table, "values": {**table["values"], "x": {"rx_crc_err": "other"}}})

    def test_the_headers_of_the_older_release_are_rendered_by_its_own_generators(self):
        tags = names_guard.wire_guard.git(HERE, "tag", "--list", "bridle-v0.8.*").stdout.split()
        if not tags:
            self.skipTest("no bridle-v0.8.* tag in this clone")
        headers = names_guard.tag_headers(HERE, tags[0])
        self.assertIsInstance(headers, dict, headers)
        self.assertIn("static constexpr uint8_t PROTO_MINOR = 8;", headers["protocol"])
        self.assertIn("static constexpr uint32_t TURNAROUND_US = 300;", headers["protocol"])

    def test_generators_imported_from_elsewhere_are_an_error(self):
        # A `bridle` that is not the one asked for (here a link to the tree's) would compare the tree with itself.
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "bridle").symlink_to(HERE / "python" / "bridle")
            result = names_guard.render_headers(Path(tmp), HERE)
        self.assertIsInstance(result, str)
        self.assertIn("the generators came from", result)

    def test_the_guard_fails_when_the_headers_differ_or_cannot_be_rendered(self):
        tags = names_guard.wire_guard.git(HERE, "tag", "--list", "bridle-v0.8.*").stdout.split()
        if not tags:
            self.skipTest("no bridle-v0.8.* tag in this clone")
        real = names_guard.tag_headers(HERE, tags[0])
        changed = {**real, "scenarios": [*real["scenarios"], "    0xFF,"]}
        for headers, expected in ((changed, "bridle_scenarios.h differs"), ("boom", "cannot be rendered: boom")):
            out = io.StringIO()
            with self.subTest(expected=expected), mock.patch.object(names_guard, "tag_headers", return_value=headers), \
                    mock.patch.object(names_guard, "yaml", _AsNamesOnly), contextlib.redirect_stdout(out):
                self.assertEqual(names_guard.check(HERE), 1)
            self.assertIn(expected, out.getvalue())


if __name__ == "__main__":
    unittest.main()
