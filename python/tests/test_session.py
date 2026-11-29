"""Session recordings and the session linter (python/bridle/session.py, SPECIFICATION.md §12.1).

Positive cases are the spec's own scenarios rendered as traces (scenario_traces.py): a conforming
co-processor's conversation must lint clean. Negative cases are the fixtures in sessions/, one per
rule, each of which must be reported under exactly that rule.
"""

from __future__ import annotations

import contextlib
import io
import re
import tempfile
import unittest
from pathlib import Path

import jsonschema
import yaml

from bridle import bridle
from bridle import session

from . import scenario_traces

SESSIONS = Path(__file__).resolve().parent / "sessions"
SCHEMA = yaml.safe_load((bridle.KSY_PATH.parent / "session.schema.yaml").read_text())
SPEC_TEXT = bridle.SPEC_PATH.read_text()


def _spec_section_12_1() -> str:
    return SPEC_TEXT[SPEC_TEXT.index("### 12.1"):]


def _spec_rules() -> set[str]:
    return set(re.findall(r"^\| `([a-z_]+)` \| ", _spec_section_12_1(), re.M)) - {"[bridle]"}


SOURCE = {"origin": "synthetic-bootstrap", "recorded_by": "a test", "description": "boot and one tx"}


class SourceBlock(unittest.TestCase):
    """Where a recording came from (session.schema.yaml `source`)."""

    def trace(self):
        return scenario_traces.render(scenario_traces.scenarios()[0])

    def test_from_log_writes_the_block_before_the_messages_when_given(self):
        recording = session.from_log(self.trace(), source=SOURCE)
        self.assertEqual(recording["source"], SOURCE)
        self.assertEqual(list(recording), ["protocol", "header", "source", "messages"])
        jsonschema.validate(recording, SCHEMA)

    def test_a_recording_without_the_block_stays_valid(self):
        recording = session.from_log(self.trace())
        self.assertNotIn("source", recording)
        jsonschema.validate(recording, SCHEMA)

    def test_the_schema_refuses_an_unknown_origin_or_a_missing_key(self):
        recording = session.from_log(self.trace(), source=SOURCE)
        for bad in ({**SOURCE, "origin": "dreamed-up"}, {"origin": "own-hardware", "recorded_by": "x"},
                    {**SOURCE, "extra": 1}):
            with self.assertRaises(jsonschema.ValidationError, msg=str(bad)):
                jsonschema.validate({**recording, "source": bad}, SCHEMA)

    def test_the_origins_are_the_corpus_vocabulary(self):
        self.assertEqual(set(SCHEMA["properties"]["source"]["properties"]["origin"]["enum"]),
                         set(session.SOURCE_ORIGINS))

    def test_the_cli_takes_the_three_options_together_or_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, out = Path(tmp) / "t.log", Path(tmp) / "s.yaml"
            log.write_text(self.trace())
            args = ["session.py", "from-log", str(log), "-o", str(out)]
            self.assertEqual(session.main(args + ["--source-origin", "own-hardware", "--source-recorded-by", "me",
                                                  "--source-description", "d"]), 0)
            self.assertEqual(yaml.safe_load(out.read_text())["source"]["origin"], "own-hardware")
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                session.main(args + ["--source-origin", "own-hardware"])

    def test_the_written_recording_has_no_yaml_anchors(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, out = Path(tmp) / "t.log", Path(tmp) / "s.yaml"
            log.write_text(self.trace())
            self.assertEqual(session.main(["session.py", "from-log", str(log), "-o", str(out)]), 0)
            self.assertNotRegex(out.read_text(), r"[&*]id\d+")

    def test_validate_reports_a_recording_the_schema_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            good, bad = Path(tmp) / "good.yaml", Path(tmp) / "bad.yaml"
            good.write_text(yaml.safe_dump(session.from_log(self.trace(), source=SOURCE)))
            bad.write_text(yaml.safe_dump({**session.from_log(self.trace()), "source": {"origin": "nope"}}))
            self.assertEqual(session.validate_files([good]), 0)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(session.validate_files([bad]), 1)
            self.assertIn("bad.yaml", out.getvalue())

    def test_validate_reports_a_hex_that_does_not_match_its_message(self):
        recording = session.from_log(self.trace(), source=SOURCE)
        self.assertEqual(session.hex_problems(recording), [])
        # edited by hand: one byte of the body changed, the CRC left as it was
        edited = yaml.safe_load(yaml.safe_dump(recording))
        text = edited["messages"][0]["hex"]
        edited["messages"][0]["hex"] = text[:20] + ("0" if text[20] != "0" else "1") + text[21:]
        self.assertRegex(session.hex_problems(edited)[0], r"message 0 .*hex does not decode: .*crc")
        # a valid frame of another message
        swapped = yaml.safe_load(yaml.safe_dump(recording))
        swapped["messages"][1]["hex"] = recording["messages"][3]["hex"]
        self.assertRegex(session.hex_problems(swapped)[0], r"message 1: hex decodes to")
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "edited.yaml"
            bad.write_text(yaml.safe_dump(edited))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(session.validate_files([bad]), 1)
            self.assertIn("edited.yaml: message 0", out.getvalue())

    def test_a_host_command_kept_without_fields_still_has_to_frame(self):
        short_tune = bridle.frame(bridle.MSG_TYPE["rx_on"], 5, b"\x00")[0].hex()  # a body the layout refuses: malformed
        recording = session.from_log(f"[bridle] > 0 {short_tune}\n")
        self.assertEqual(recording["messages"][0]["fields"], {})
        self.assertEqual(session.hex_problems(recording), [])
        recording["messages"][0]["hex"] = short_tune[:-1] + ("0" if short_tune[-1] != "0" else "1")  # CRC broken
        self.assertRegex(session.hex_problems(recording)[0], "hex does not decode")


class ScenarioTraces(unittest.TestCase):
    def test_every_scenario_lints_clean_and_matches_the_schema(self):
        for scenario in scenario_traces.scenarios():
            with self.subTest(scenario["name"]):
                recording = session.from_log(scenario_traces.render(scenario))
                jsonschema.validate(recording, SCHEMA)
                self.assertEqual([str(v) for v in session.check(recording)], [])

    def test_header_comes_from_ready(self):
        recording = session.from_log(scenario_traces.render(scenario_traces.scenarios()[0]), host_version="2026.9")
        header = recording["header"]
        self.assertEqual((header["mcu"], header["proto"], header["host_version"]),
                         ("nrf52840", bridle.PROTO_VERSION, "2026.9"))
        self.assertEqual([r["radio"] for r in header["radios"]], [0, 1])


class UndecodableHostCommands(unittest.TestCase):
    """A malformed command stays in the trace, so the `malformed` that answers it has a command."""

    def _trace(self, host_hex: str, reply: dict) -> str:
        decoded, _ = bridle.frame(bridle.MSG_TYPE["error"], 0, bridle.encode_body("error", reply))
        return f"[bridle] > 5 {host_hex}\n[bridle] < 6 {decoded.hex()}\n"

    def _short_tune(self) -> str:
        body = bridle.encode_body("rx_on", {"radio": 0, "freq_hz": bridle.CH20, "force": False})[:-2]
        return bridle.frame(bridle.MSG_TYPE["rx_on"], 7, body)[0].hex()

    def test_a_host_command_with_a_short_body_is_kept_by_its_type_number(self):
        reply = {"cmd_seq": 7, "code": "malformed", "detail": 0}
        recording = session.from_log(self._trace(self._short_tune(), reply))
        first = recording["messages"][0]
        self.assertEqual((first["msg_type"], first["seq"], first["fields"]), (bridle.MSG_TYPE["rx_on"], 7, {}))
        jsonschema.validate(recording, SCHEMA)
        self.assertEqual([str(v) for v in session.check(recording)], [])

    def test_a_host_command_with_a_bad_crc_is_still_an_error(self):
        corrupted = self._short_tune()[:-2] + "00"
        with self.assertRaisesRegex(session.TraceError, "does not decode"):
            session.from_log(f"[bridle] > 5 {corrupted}\n")

    def test_a_coprocessor_message_that_does_not_decode_is_still_an_error(self):
        body = bridle.encode_body("rx_overflow", {"dropped": 3})[:-1]
        decoded, _ = bridle.frame(bridle.MSG_TYPE["rx_overflow"], 0, body)
        with self.assertRaisesRegex(session.TraceError, "does not decode"):
            session.from_log(f"[bridle] < 5 {decoded.hex()}\n")


class NegativeFixtures(unittest.TestCase):
    def test_each_fixture_violates_exactly_its_rule(self):
        for path in sorted(SESSIONS.glob("*.log")):
            with self.subTest(path.name):
                violations = session.check(session.from_log(path.read_text()))
                self.assertTrue(violations, "the fixture must be reported")
                self.assertEqual({v.rule for v in violations}, {path.stem.split("-")[0]})

    def test_every_documented_rule_has_a_fixture(self):
        # `<rule>.log`, and `<rule>-<variant>.log` for a rule with more than one way to be broken
        self.assertEqual(_spec_rules(), {p.stem.split("-")[0] for p in SESSIONS.glob("*.log")})

    def test_a_second_reply_and_a_reply_of_the_wrong_type_are_each_reported(self):
        for name, wanted in (("cmd_seq-second-reply", "second reply"), ("cmd_seq-wrong-reply", "answers rx_on")):
            with self.subTest(name):
                texts = [v.text for v in session.check(session.from_log((SESSIONS / f"{name}.log").read_text()))]
                self.assertTrue(any(wanted in t for t in texts), texts)

    def test_every_command_needs_a_reply_not_only_the_ones_with_a_payload(self):
        texts = [v.text for v in session.check(session.from_log((SESSIONS / "unanswered-ack.log").read_text()))]
        self.assertEqual(texts, ["rx_on (seq 40) got no reply"])


class TraceFormat(unittest.TestCase):
    def test_spec_examples_parse(self):
        blocks = re.findall(r"```\n(\[bridle\].*?)```", _spec_section_12_1(), re.S)
        recording = session.from_log("".join(blocks))
        self.assertEqual([m["msg_type"] for m in recording["messages"]], ["get_rssi", "rssi", "log"])
        self.assertEqual(len(bytes.fromhex(recording["messages"][2]["hex"])), 145)

    def test_prefixes_and_other_lines_are_ignored(self):
        text = "[12:00:01][D][bridle:042]: [bridle] > 1234 0711004c00\nboot noise\n"
        self.assertEqual(session.from_log(text)["messages"][0]["host_ms"], 1234)

    def test_broken_traces_are_rejected(self):
        long_line = "[bridle] < 1 1/2 " + "00" * 129
        cases = {
            "does not decode": "[bridle] > 1 0711004c01",
            "malformed": "[bridle] > x 0711004c00",
            "ends after part": "[bridle] < 1 1/2 892b03",
            "does not continue": "[bridle] < 1 2/2 892b03",
            "at most": long_line,
        }
        for needle, text in cases.items():
            with self.subTest(needle), self.assertRaisesRegex(session.TraceError, needle):
                session.from_log(text + "\n")


class WrappedClock(unittest.TestCase):
    """`t_us` wraps every 71.6 minutes: events far apart by the host's clock are not compared (§2, §12.1)."""

    @staticmethod
    def _events(*events) -> dict:
        """A recording from (host_ms, name, fields) triples after a boot `ready`, counters in order."""
        messages = [{"dir": "coproc_to_host", "host_ms": 0, "msg_type": "ready", "seq": 0, "fields": {"cmd_seq": 0}}]
        commands = 0
        for seq, (host_ms, name, fields) in enumerate(events, start=1):
            if name == "tx_done":  # a reply answers a command: send the tx it answers first
                commands += 1
                messages.insert(commands, {"dir": "host_to_coproc", "host_ms": 0, "msg_type": "tx", "seq": commands,
                                           "fields": {"radio": 0}})
                fields = {"strobe_sent": 0, "strobe_late": 0, **fields, "cmd_seq": commands}
            messages.append({"dir": "coproc_to_host", "host_ms": host_ms, "msg_type": name, "seq": seq,
                             "fields": {"radio": 0, **fields}})
        return {"messages": messages}

    @staticmethod
    def _tx_done(host_ms, start, end):
        return (host_ms, "tx_done", {"cmd_seq": 0, "t_main_start_us": start, "t_main_end_us": end})

    @staticmethod
    def _rx(host_ms, t_us):
        return (host_ms, "rx_frame", {"t_sync_us": t_us})

    def _rules(self, *events) -> list[str]:
        # These recordings have no host commands to speak of; the heartbeat rule has its own tests.
        return [v.rule for v in session.check(self._events(*events)) if v.rule != "heartbeat"]

    def test_an_rx_forty_minutes_after_the_last_tx_done_is_clean(self):
        # 3_000_000_000 µs is more than half a clock period past 1_200_000: a wrapped difference reads as "before".
        self.assertEqual(self._rules(self._tx_done(100, 1_000_000, 1_200_000),
                                     self._rx(100 + 40 * 60_000, 3_000_000_000)), [])

    def test_a_silent_gap_of_forty_minutes_on_a_radio_is_clean(self):
        self.assertEqual(self._rules(self._rx(1000, 1_000_000), self._rx(1000 + 40 * 60_000, 3_000_000_000)), [])

    def test_an_rx_that_precedes_the_transmission_but_follows_its_tx_done_is_still_reported(self):
        self.assertEqual(self._rules(self._tx_done(1000, 1_000_000, 1_200_000), self._rx(1100, 500_000)), ["ordering"])

    def test_an_rx_inside_the_transmission_is_still_reported(self):
        self.assertEqual(self._rules(self._tx_done(1000, 1_000_000, 1_200_000), self._rx(1100, 1_100_000)), ["ordering"])

    def test_nearby_events_that_run_backwards_are_still_reported(self):
        self.assertEqual(self._rules(self._rx(1000, 3_000_000), self._rx(2000, 2_000_000)), ["t_us"])

    def test_a_frame_after_the_transmission_ends_closes_its_window(self):
        # The old frame after it is time running back, which the t_us rule reports, not the ordering rule.
        self.assertEqual(self._rules(self._tx_done(1000, 1_000_000, 1_200_000), self._rx(1100, 2_000_000),
                                     self._rx(1200, 500_000)), ["t_us"])


def _line(direction: str, ms: int, msg: str, seq: int, fields: dict) -> str:
    decoded, _ = bridle.frame(bridle.MSG_TYPE[msg], seq, bridle.encode_body(msg, fields))
    return f"[bridle] {direction} {ms} {decoded.hex()}"


def _ready(ms: int, seq: int, cmd_seq: int, cause: str) -> str:
    ready = {**next(v for v in bridle.POSITIVE if v[0] == "ready_nrf52840_boot")[4], "cmd_seq": cmd_seq}
    ready["info"] = [i for i in ready["info"] if i["id"] != "reset_cause"] + [{"id": "reset_cause", "value": cause}]
    return _line("<", ms, "ready", seq, ready)


def _stats(ms: int, seq: int, cmd_seq: int) -> str:
    return _line("<", ms, "stats", seq, {"cmd_seq": cmd_seq, **{n: 0 for n in bridle.STATS_FIELDS}, "uptime_ms": ms})


def _get_stats(ms: int, seq: int) -> str:
    return _line(">", ms, "get_stats", seq, {"reset_after_read": False})


class Heartbeat(unittest.TestCase):
    """The host sends a command at least every 30 s (SPECIFICATION.md §7); 2 s of margin."""

    def _rules(self, *lines: str) -> list[str]:
        return [v.rule for v in session.check(session.from_log("\n".join(lines) + "\n"))]

    def test_a_command_every_thirty_seconds_is_clean(self):
        lines = [_ready(0, 0, 0, "pin")]
        for k in range(1, 6):
            lines += [_get_stats(k * 30_000, k), _stats(k * 30_000 + 5, k, k)]
        self.assertEqual(self._rules(*lines), [])

    def test_events_do_not_count_as_commands(self):
        lines = [_ready(0, 0, 0, "pin"), _get_stats(100, 1), _stats(105, 1, 1)]
        lines += [_line("<", 2000 * k, "rx_overflow", k + 1, {"dropped": 1}) for k in range(1, 30)]
        lines += [_get_stats(60_000, 2), _stats(60_005, 31, 2)]
        self.assertEqual(self._rules(*lines), ["heartbeat"])

    def test_the_boundary_is_thirty_two_seconds_between_commands(self):
        base = [_ready(0, 0, 0, "pin"), _get_stats(100, 1), _stats(105, 1, 1)]
        ok = base + [_get_stats(100 + session.HEARTBEAT_MS, 2), _stats(100 + session.HEARTBEAT_MS + 5, 2, 2)]
        late = base + [_get_stats(101 + session.HEARTBEAT_MS, 2), _stats(101 + session.HEARTBEAT_MS + 5, 2, 2)]
        self.assertEqual(self._rules(*ok), [])
        self.assertEqual(self._rules(*late), ["heartbeat"])

    def test_a_recording_that_ends_in_host_silence_is_reported_once(self):
        lines = [_ready(0, 0, 0, "pin"), _get_stats(100, 1), _stats(105, 1, 1),
                 _line("<", 90_000, "rx_overflow", 2, {"dropped": 1})]
        self.assertEqual(self._rules(*lines), ["heartbeat"])

    def test_a_boot_starts_the_count_again(self):
        lines = [_ready(0, 0, 0, "pin"), _get_stats(100, 1), _stats(105, 1, 1), _ready(50_000, 0, 0, "watchdog"),
                 _get_stats(60_000, 2), _stats(60_005, 1, 2)]
        self.assertEqual(self._rules(*lines), [])


class Takeover(unittest.TestCase):
    """The `ready` that answers a taking `hello` restarts the message counter at 0 and is not a boot (SPECIFICATION.md §2.1)."""

    def _lines(self, counter: int) -> list[str]:
        return [_ready(0, 0, 0, "pin"), _get_stats(100, 1), _stats(105, 1, 1),
                _line(">", 61_000, "hello", 2, {}), _ready(61_005, counter, 2, "link_takeover"),
                _get_stats(62_000, 3), _stats(62_005, counter + 1, 3)]

    def test_a_takeover_ready_with_counter_zero_is_not_a_counter_violation(self):
        # The previous host's last command was 61 s ago; this is another host, with its own trace.
        self.assertEqual([v.rule for v in session.check(session.from_log("\n".join(self._lines(0)) + "\n"))],
                         ["heartbeat"], "the first host's silence is the only thing reported")

    def test_a_takeover_ready_that_neither_restarts_nor_continues_the_counter_is_reported(self):
        rules = [v.rule for v in session.check(session.from_log("\n".join(self._lines(5)) + "\n"))]
        self.assertIn("counter", rules)

    def test_a_later_hello_after_a_takeover_continues_the_counter(self):
        # Every `ready` until the next reboot says link_takeover; one that answers a later `hello` is no takeover.
        lines = self._lines(0) + [_line(">", 63_000, "hello", 4, {}), _ready(63_005, 2, 4, "link_takeover"),
                                  _get_stats(64_000, 5), _stats(64_005, 3, 5)]
        self.assertEqual([v.rule for v in session.check(session.from_log("\n".join(lines) + "\n"))], ["heartbeat"])

    def test_the_takeover_cause_decodes_by_name(self):
        recording = session.from_log("\n".join(self._lines(0)) + "\n")
        ready = [m for m in recording["messages"] if m["msg_type"] == "ready"][1]
        self.assertEqual(next(i["value"] for i in ready["fields"]["info"] if i["id"] == "reset_cause"), "link_takeover")


class SinceFilter(unittest.TestCase):
    """A recording migrated from an earlier version is checked against the rules of that version only."""

    def _recording(self, **extra) -> dict:
        recording = session.from_log((SESSIONS / "heartbeat.log").read_text())
        return {**recording, **extra}

    def test_a_trace_and_an_unmigrated_recording_fail_the_new_rule(self):
        self.assertEqual({v.rule for v in session.check(self._recording())}, {"heartbeat"})

    def test_a_recording_migrated_from_0_5_passes_it(self):
        recording = self._recording(migrated={"from": "0.5", "steps": ["0.5->0.6"], "tool": "t",
                                              "original_sha256": "0" * 64})
        self.assertEqual(session.check(recording), [])

    def test_a_recording_migrated_from_0_6_fails_it(self):
        recording = self._recording(migrated={"from": "0.6", "steps": ["0.6->0.7"], "tool": "t",
                                              "original_sha256": "0" * 64})
        self.assertEqual({v.rule for v in session.check(recording)}, {"heartbeat"})

    def test_older_rules_still_apply_to_a_migrated_recording(self):
        recording = session.from_log((SESSIONS / "strobe.log").read_text())
        recording["migrated"] = {"from": "0.5", "steps": ["0.5->0.6"], "tool": "t", "original_sha256": "0" * 64}
        self.assertEqual({v.rule for v in session.check(recording)}, {"strobe"})

    def test_the_spec_table_states_the_same_since_as_the_linter(self):
        rows = dict(re.findall(r"^\| `([a-z_]+)` \| ([0-9.]+) \| ", _spec_section_12_1(), re.M))
        self.assertEqual(rows, session.RULE_SINCE)


class CommandLine(unittest.TestCase):
    def _main(self, *argv) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = session.main(["session.py", *map(str, argv)])
        return code, out.getvalue()

    def test_check_exit_codes(self):
        self.assertEqual(self._main("check", SESSIONS / "strobe.log")[0], 1)
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "ok.log"
            trace.write_text(scenario_traces.render(scenario_traces.scenarios()[0]))
            recording = Path(tmp) / "ok.yaml"
            self.assertEqual(self._main("from-log", trace, "-o", recording)[0], 0)
            code, text = self._main("check", recording)
            self.assertEqual((code, text), (0, f"ok: {len(session.load(recording)['messages'])} messages\n"))
            self.assertRegex(text, r"^ok: [1-9]\d* messages\n$")
            (Path(tmp) / "bad.log").write_text("[bridle] > 1 0711004c01\n")
            self.assertEqual(self._main("check", Path(tmp) / "bad.log")[0], 2)


if __name__ == "__main__":
    unittest.main()
