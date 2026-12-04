"""The C++ headers generated from the spec package compile, are deterministic and are complete.

They are what every C++ codec (a host driver, a co-processor firmware) takes its codes and its
test vectors from, so a generator bug would reach both repositories at once.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import yaml

from bridle import bridle
from bridle import cpp_gen

VECTORS_PATH = bridle.KSY_PATH.parent / "vectors.yaml"
SCENARIOS_PATH = bridle.KSY_PATH.parent / "scenarios.yaml"


class EnumsHeader(unittest.TestCase):
    def setUp(self):
        self.text = cpp_gen.protocol_header()

    def test_is_deterministic(self):
        self.assertEqual(cpp_gen.protocol_header(), self.text)

    def test_names_every_enum_value(self):
        for enum in bridle.KSY["enums"]:
            body = re.search(rf"enum class {cpp_gen._camel(enum)} : \w+ \{{(.*?)\n\}};", self.text, re.S)
            self.assertIsNotNone(body, enum)
            for value, entry in bridle._enum_entries(enum).items():
                self.assertIn(f"  {entry['id'].upper()} = 0x{value:02X},", body.group(1), f"{enum}.{entry['id']}")

    def test_names_every_named_bit(self):
        for name, width, bits in cpp_gen._bit_groups():
            for field, bit, _ in bits:
                self.assertIn(f"static constexpr uint{width}_t {field.upper()} = uint{width}_t(1) << {bit};", self.text)
        caps = next(bits for name, _, bits in cpp_gen._bit_groups() if name == "radio_caps")
        self.assertEqual([(f, bit) for f, bit, _ in caps],
                         [(f, i) for i, f in enumerate(bridle.RADIO_CAPS_BITS) if not bridle.is_reserved(f)],
                         "a bit keeps its number, a retired one is no mask")
        self.assertNotIn("RETIRED_4", self.text)

    def test_the_get_rssi_reply_bound_is_a_constant_only_once_it_is_stated(self):
        with unittest.mock.patch.object(bridle, "rssi_reply_bound_us", return_value=None):
            self.assertNotIn("GET_RSSI_REPLY_US", cpp_gen.protocol_header(), "pending: no constant, a port that uses one does not build")
        with unittest.mock.patch.object(bridle, "rssi_reply_bound_us", return_value=450):
            self.assertIn("static constexpr uint32_t GET_RSSI_REPLY_US = 450;", cpp_gen.protocol_header())

    def test_carries_the_protocol_version(self):
        self.assertIn(f"PROTO_MAJOR = {bridle.PROTO_MAJOR};", self.text)
        self.assertIn(f"PROTO_MINOR = {bridle.PROTO_MINOR};", self.text)

    def test_storage_follows_the_ksy(self):
        self.assertEqual(cpp_gen._enum_storage("chip"), "uint16_t")
        self.assertEqual(cpp_gen._enum_storage("msg_type"), "uint8_t")

    def test_carries_the_protocol_version_and_no_release_tag(self):
        text = cpp_gen.protocol_header()
        self.assertIn(f"PROTO_MAJOR = {bridle.PROTO_MAJOR};", text)
        self.assertIn(f"PROTO_MINOR = {bridle.PROTO_MINOR};", text)
        self.assertNotIn("SPEC_TAG", text, "a release tag would change the header at every patch release")

    def test_rejects_a_bad_namespace(self):
        with self.assertRaises(ValueError):
            cpp_gen.sessions_header([], "not a namespace")


class VectorsHeader(unittest.TestCase):
    def test_is_deterministic_and_has_every_vector(self):
        text = cpp_gen.vectors_header(VECTORS_PATH)
        self.assertEqual(cpp_gen.vectors_header(VECTORS_PATH), text)
        names = re.findall(r'^    \{"([a-z0-9_]+)"', text, re.M)
        self.assertEqual(names, [v["name"] for v in bridle.build_vectors()["vectors"]])


class SessionsHeader(unittest.TestCase):
    """Recorded sessions as constexpr tables."""

    @staticmethod
    def recording(source=True):
        from bridle import session
        from . import scenario_traces
        return session.from_log(scenario_traces.render(scenario_traces.scenarios()[1]),
                                source={"origin": "synthetic-bootstrap", "recorded_by": "t",
                                        "description": 'says "hi"'} if source else None)

    def test_every_message_is_a_row_with_its_direction_time_and_bytes(self):
        recording = self.recording()
        text = cpp_gen.sessions_header([("one", recording)])
        self.assertEqual(cpp_gen.sessions_header([("one", recording)]), text, "deterministic")
        rows = re.findall(r"^    \{(true|false), (\d+), SESSION_0_MESSAGE_(\d+), (\d+)\},", text, re.M)
        self.assertEqual(len(rows), len(recording["messages"]))
        for (from_host, ms, _, length), message in zip(rows, recording["messages"]):
            self.assertEqual(from_host == "true", message["dir"] == "host_to_coproc")
            self.assertEqual((int(ms), int(length)), (message["host_ms"], len(bytes.fromhex(message["hex"]))))
        self.assertIn(f"SESSION_COUNT = 1;", text)

    def test_the_source_and_header_are_quoted_into_the_session_row(self):
        text = cpp_gen.sessions_header([("one", self.recording())])
        self.assertIn('{"one", "synthetic-bootstrap", "says \\"hi\\"", ', text)
        self.assertIn('{"two", "", "", ', cpp_gen.sessions_header([("two", self.recording(source=False))]))

    def test_no_sessions_still_gives_a_compilable_table(self):
        text = cpp_gen.sessions_header([])
        self.assertIn("SESSION_COUNT = 0;", text)
        self.assertIn('{"", "", "", "", "", nullptr, 0},', text)

    @unittest.skipUnless(shutil.which("g++"), "g++ not installed")
    def test_compiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "s.h").write_text(cpp_gen.sessions_header([("a", self.recording()), ("b", self.recording(False))],
                                                             "bridle"))
            (tmp / "m.cpp").write_text('#include "s.h"\nstatic_assert(bridle::SESSION_COUNT == 2, "");\n'
                                       "int main() { return bridle::SESSIONS[0].message_count > 0 ? 0 : 1; }\n")
            result = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "m.cpp", "-o", "t"], cwd=tmp,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_cli_writes_the_header(self):
        from bridle import session
        with tempfile.TemporaryDirectory() as tmp:
            rec, out = Path(tmp) / "a_session.yaml", Path(tmp) / "out.h"
            rec.write_text(yaml.safe_dump(self.recording()))
            self.assertEqual(session.main(["session.py", "gen-cpp", str(out), str(rec)]), 0)
            self.assertIn('{"a_session", "synthetic-bootstrap"', out.read_text())


class ScenariosHeader(unittest.TestCase):
    """The co-processor's side of the 802.15.4 scenarios, completed to whole messages."""

    @classmethod
    def setUpClass(cls):
        import yaml
        cls.scenarios = [s for s in yaml.safe_load(SCENARIOS_PATH.read_text())["scenarios"]
                         if s["profile"] == cpp_gen.SCENARIO_PROFILE]

    def test_is_deterministic_and_lists_the_802154_scenarios_in_file_order(self):
        text = cpp_gen.scenarios_header(SCENARIOS_PATH)
        self.assertEqual(cpp_gen.scenarios_header(SCENARIOS_PATH), text)
        names = re.findall(r'^    \{"([a-z0-9_]+)", SCENARIO_', text, re.M)
        self.assertEqual(names, [s["name"] for s in self.scenarios])
        self.assertNotIn("boot_handshake", names, "a scenario of another profile is not rendered")

    def test_ordering_around_tx_is_rx_then_tx_done_then_rx(self):
        scenario = next(s for s in self.scenarios if s["name"] == "ordering_around_tx")
        hosts, events = cpp_gen.scenario_events(scenario)
        self.assertEqual([(h["t_us"], h["msg_type"], h["seq"]) for h in hosts], [(1000, "tx", 10)])
        got = [(e["t_us"], e["answers"], bridle.decode_message(e["message"])[0]) for e in events]
        self.assertEqual(got, [(2000, -1, "rx_frame"), (4000, 0, "tx_done"), (6000, -1, "rx_frame")])

    def test_every_message_is_whole_and_carries_the_fields_its_step_asserts(self):
        for scenario in self.scenarios:
            _, events = cpp_gen.scenario_events(scenario)
            expects = [st for st in scenario["steps"] if "expect" in st]
            expanded = [st["expect"] for st in expects for _ in range(st["expect"].get("count", {}).get("max", 1))]
            self.assertEqual(len(events), len(expanded), scenario["name"])
            for event, expect in zip(events, expanded):
                bridle.parse_message(event["message"])  # length and CRC
                name, seq, fields = bridle.decode_message(event["message"])
                self.assertEqual(seq, 0, "the message counter is the player's to set")
                self.assertEqual(name, expect["msg_type"])
                self.assertEqual(bridle.field_mismatches(expect["fields"], fields), [], scenario["name"])

    def test_a_run_of_events_is_expanded_to_its_maximum(self):
        scenario = next(s for s in self.scenarios if s["name"] == "scan_catches_short_train_then_resumes")
        _, events = cpp_gen.scenario_events(scenario)
        self.assertEqual(len(events), 1 + 8 + 1 + 12, "the ack of the rx_scan, then the run, then one more rx")

    def test_rx_takes_its_payload_from_the_air_frames_in_order(self):
        scenario = next(s for s in self.scenarios if s["name"] == "scan_catches_short_train_then_resumes")
        _, events = cpp_gen.scenario_events(scenario)
        rx = [e for e in events if bridle.decode_message(e["message"])[0] == "rx_frame"]
        payloads = [bridle.decode_message(e["message"])[2]["payload"] for e in rx[:3]]
        # wake frames 00 00 07, 00 00 06, 00 00 05, each with the FCS of its PSDU
        self.assertEqual([p[:6] for p in payloads], ["000007", "000006", "000005"])
        self.assertEqual(payloads[0][6:], cpp_gen._fcs(bytes.fromhex("000007")).hex())

    def test_neutral_values_follow_the_answered_command(self):
        host = {"t_us": 1000, "msg_type": "tx", "seq": 30,
                "fields": {"payload": "01696f0a00fedcba123456000104", "cca_threshold_dbm": -75,
                           "strobe": {"count": 8}}}
        done = cpp_gen.complete_event("tx_done", {}, 4000, host, None)
        self.assertEqual(done["t_main_start_us"], 2000, "one start-latency bound after the tx arrived")
        self.assertEqual(done["t_main_end_us"] - done["t_main_start_us"], (6 + 14 + 2) * 32)
        self.assertEqual(done["strobe_sent"], 8)
        self.assertEqual(done["cmd_seq"], 30)
        busy = cpp_gen.complete_event("error", {"code": "channel_busy"}, 2000, host, None)
        self.assertEqual(busy["detail"], (-75) & 0xFFFF, "the threshold is the lowest level that counts as busy")
        self.assertEqual(cpp_gen.complete_event("error", {"code": "radio_busy"}, 2000, host, None)["detail"], 0)

    def test_asserted_fields_are_never_overridden(self):
        host = {"t_us": 0, "msg_type": "tx", "seq": 5, "fields": {"payload": ""}}
        done = cpp_gen.complete_event("tx_done", {"t_main_start_us": 7, "strobe_sent": 3}, 0, host, None)
        self.assertEqual((done["t_main_start_us"], done["strobe_sent"]), (7, 3))

    def test_a_bad_fcs_shows_as_a_bad_fcs_state(self):
        air = {"freq_hz": 2450000000, "psdu_hex": "01696f0a00fedcba123456000103", "fcs": "bad", "end_us": 700}
        rx = cpp_gen.complete_event("rx_frame", {}, 900, None, air)
        self.assertEqual(rx["fcs"], "bad")
        self.assertEqual(rx["t_sync_us"], 700)
        self.assertNotEqual(rx["payload"][-4:], cpp_gen._fcs(bytes.fromhex(air["psdu_hex"])).hex())

    def test_an_event_type_without_neutral_values_is_refused(self):
        with self.assertRaises(ValueError):
            cpp_gen.complete_event("ready", {}, 0, None, None)

    def test_a_reply_that_answers_no_host_step_is_refused(self):
        scenario = {"name": "bogus", "steps": [{"t_us": 5, "expect": {"msg_type": "tx_done", "fields": {"cmd_seq": 9}}}]}
        with self.assertRaises(ValueError):
            cpp_gen.scenario_events(scenario)


@unittest.skipUnless(shutil.which("g++"), "g++ not installed")
class Compiles(unittest.TestCase):
    """Both headers, included twice from two translation units, compile and link as C++17, and
    their values agree with the reference codec."""

    CHECKS = """
#include "protocol.h"
#include "vectors.h"
#include "scenarios.h"
static_assert(bridle::SCENARIO_COUNT == {scenarios}, "scenarios");
static_assert(static_cast<unsigned>(bridle::MsgType::HELLO) == {hello}, "msg_type");
static_assert(static_cast<unsigned>(bridle::Chip::SX1262) == {chip}, "chip");
static_assert(bridle::is_command(0x03) && !bridle::is_command(0x82), "is_command");
static_assert(bridle::is_reply(0x82) && !bridle::is_reply(0xC1), "is_reply");
static_assert(bridle::is_event(0xC1) && !bridle::is_event(0x82), "is_event");
static_assert(bridle::is_known_command(0x0A) && !bridle::is_known_command(0x0B), "retired 0x0B");
static_assert(bridle::is_loader_command(0x01) && bridle::is_loader_command(0x71) && !bridle::is_loader_command(0x70),
              "a loader answers hello and the update messages, not enter_loader");
static_assert(bridle::IMAGE_HEADER_BYTES == 171 && bridle::FW_DATA_MAX_BYTES == 240, "image header and chunk size");
static_assert(bridle::reply_type_of(0x03) == 0x82, "rx_on is answered ack");
static_assert(bridle::field::tx::PREAMBLE_BYTES == {preamble_field}, "field index");
static_assert(bridle::profile_gfsk_raw::THEN_RX_TURNAROUND_US == {turnaround}, "turnaround");
static_assert(bridle::radio_caps::CCA == (1u << {cca}), "radio_caps");
static_assert(bridle::tx_flags::THEN_RX == 1, "tx flags");
static_assert(bridle::VECTOR_COUNT == {count}, "vectors");
"""

    def test_compiles_and_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "protocol.h").write_text(cpp_gen.protocol_header())
            (tmp / "vectors.h").write_text(cpp_gen.vectors_header(VECTORS_PATH))
            (tmp / "scenarios.h").write_text(cpp_gen.scenarios_header(SCENARIOS_PATH))
            checks = self.CHECKS.format(hello=bridle.MSG_TYPE["hello"], chip=bridle.CHIP["sx1262"], preamble_field=bridle.field_index("tx", "preamble_bytes"),
                                        turnaround=bridle._enum_entries("phy_profile")[1]["-then-rx-turnaround-us"],
                                        cca=bridle.RADIO_CAPS_BITS.index("cca"),
                                        count=len(bridle.build_vectors()["vectors"]),
                                        scenarios=sum(1 for sc in yaml.safe_load(SCENARIOS_PATH.read_text())["scenarios"]
                                                      if sc["profile"] == cpp_gen.SCENARIO_PROFILE))
            (tmp / "a.cpp").write_text(checks + "const void *a() { return bridle::VECTORS; }\n")
            (tmp / "b.cpp").write_text(checks + "const void *a();\nint main() { return a() == bridle::VECTORS ? 0 : 1; }\n")
            result = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "a.cpp", "b.cpp", "-o", "t"],
                                    cwd=tmp, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(subprocess.run([str(tmp / "t")]).returncode, 0, "VECTORS must be one object across TUs")


class GeneratorsStaySingleSource(unittest.TestCase):
    def test_the_generator_is_scanned_and_clean(self):
        import check_spec
        modules = check_spec.single_source_modules()
        self.assertIn(Path(cpp_gen.__file__), modules)
        for module in modules:
            self.assertEqual(check_spec.hand_written_tables(module), [], module.name)


if __name__ == "__main__":
    unittest.main()
