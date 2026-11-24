"""Migrating session recordings to a later protocol version (python/bridle/migrate.py, README.md §12.1)."""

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
        jsonschema.validate(migrated, SCHEMA)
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
        jsonschema.validate(migrated, SCHEMA)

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
        jsonschema.validate(migrated, SCHEMA)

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
        jsonschema.validate(self.migrated, SCHEMA)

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
            recording["messages"][0]["fields"]["proto_minor"] = 4
            migrate.reencode(recording["messages"][0])  # a valid recording of another version in a 0.5 file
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
