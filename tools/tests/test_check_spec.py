"""The guards of check_spec.py fail on the edits they exist to catch.

Each test applies one mutation (in memory or in a temporary file, never to the package) and checks
that the guard names it. Together they keep the single-source and versioning rules of SPECIFICATION.md
from passing silently after a refactoring of the checker.
"""

from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import check_spec
from bridle import bridle


class HandWrittenTables(unittest.TestCase):
    def _found(self, source: str) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "codec.py"
            path.write_text(source)
            return check_spec.hand_written_tables(path)

    def test_literal_enum_dict_is_flagged(self):
        self.assertEqual(self._found("ERRORS = {'unknown_type': 1, 'malformed': 2}\n"), ["ERRORS"])

    def test_literal_bit_list_is_flagged(self):
        self.assertEqual(self._found("CAPS = ['strobe', 'rx_scan']\n"), ["CAPS"])

    def test_data_using_enum_names_is_not_flagged(self):
        self.assertEqual(self._found("MSG = {'code': 'busy', 'detail': 0}\nONE = ['strobe']\n"), [])

    def test_the_reference_codec_has_none(self):
        self.assertEqual(check_spec.hand_written_tables(Path(bridle.__file__)), [])


class GeneratedSpecTables(unittest.TestCase):
    def setUp(self):
        self.text = bridle.SPEC_PATH.read_text()

    def test_committed_spec_is_current(self):
        self.assertEqual(bridle.render_spec(self.text), self.text)

    def test_edited_cell_is_rewritten(self):
        edited = self.text.replace("| 1 | `unknown_type` |", "| 1 | `unknown_kind` |")
        self.assertNotEqual(edited, self.text)
        self.assertEqual(bridle.render_spec(edited), self.text)

    def test_removed_block_is_an_error(self):
        begin = bridle._GEN_BEGIN.format(source="bridle.ksy", name="error_code")
        start = self.text.index(begin)
        end = self.text.index(bridle._GEN_END, start) + len(bridle._GEN_END)
        with self.assertRaisesRegex(ValueError, "error_code"):
            bridle.render_spec(self.text[:start] + self.text[end:])

    def test_unknown_block_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "no_such_table"):
            bridle.render_spec(self.text + "\n" + bridle._GEN_BEGIN.format(source="bridle.ksy", name="no_such_table") + "\n"
                                 + bridle._GEN_END + "\n")


class Versioning(unittest.TestCase):
    def _errors(self) -> list[str]:
        errors: list[str] = []
        check_spec.check_versioning(errors)
        return errors

    def test_package_passes(self):
        self.assertEqual(self._errors(), [])

    def test_moved_frozen_message_is_caught(self):
        with mock.patch.dict(bridle.MSG_TYPE, {"hello": 0x0D}):
            self.assertTrue(any("hello" in e for e in self._errors()))

    def test_release_marker_in_development_version_is_caught(self):
        ksy = copy.deepcopy(bridle.KSY)
        ksy["enums"]["error_code"][1]["-since"] = "0.1"
        with mock.patch.object(bridle, "KSY", ksy):
            self.assertTrue(any("development version" in e for e in self._errors()))

    def _errors_with_release_version(self, version: str) -> list[str]:
        with mock.patch.object(check_spec.tomllib, "loads", return_value={"project": {"version": version}}):
            return [e for e in self._errors() if "pyproject.toml" in e]

    def test_a_release_version_without_a_patch_number_is_caught(self):
        self.assertTrue(self._errors_with_release_version(bridle.PROTO_VERSION))

    def test_a_release_version_of_another_protocol_is_caught(self):
        self.assertTrue(self._errors_with_release_version(f"{bridle.PROTO_MAJOR}.{bridle.PROTO_MINOR + 1}.0"))

    def test_any_patch_number_of_the_protocol_version_passes(self):
        self.assertEqual(self._errors_with_release_version(f"{bridle.PROTO_VERSION}.7"), [])


class Loader(unittest.TestCase):
    """What a loader serves is frozen (SPECIFICATION.md section 10.3), and the commands of its block are its own."""

    def _errors(self, ksy=None) -> list[str]:
        errors: list[str] = []
        with mock.patch.object(bridle, "KSY", ksy if ksy is not None else bridle.KSY):
            check_spec.check_loader(errors)
        return errors

    def _edited(self, edit):
        ksy = copy.deepcopy(bridle.KSY)
        edit(ksy)
        return ksy

    def test_package_passes(self):
        self.assertEqual(self._errors(), [])

    def test_a_moved_loader_message_is_caught(self):
        with mock.patch.dict(bridle.MSG_TYPE, {"fw_data": 0x7E}):
            self.assertTrue(any("fw_data" in e for e in self._errors()))

    def test_a_changed_loader_marker_is_caught(self):
        ksy = self._edited(lambda k: k["meta"]["-loader"].update(proto_major=0xFE))
        self.assertTrue(any("proto_major" in e for e in self._errors(ksy)))

    def test_a_changed_block_is_caught(self):
        ksy = self._edited(lambda k: k["meta"]["-loader"].update(block=[0x70, 0x8F]))
        self.assertTrue(any("block" in e for e in self._errors(ksy)))

    def test_a_field_added_to_the_image_header_is_caught(self):
        ksy = self._edited(lambda k: k["types"]["image_header"]["seq"].append({"id": "extra", "type": "u1"}))
        self.assertTrue(any("image_header must be" in e for e in self._errors(ksy)))

    def test_a_resized_hash_is_caught(self):
        def edit(k):
            next(f for f in k["types"]["image_header"]["seq"] if f["id"] == "sha256")["size"] = 20
        self.assertTrue(any("sha256 must stay 32" in e for e in self._errors(self._edited(edit))))

    def test_a_moved_error_code_is_caught(self):
        with mock.patch.dict(bridle.ERROR_CODE, {"bad_hash": 30}):
            self.assertTrue(any("bad_hash" in e for e in self._errors()))

    def test_a_new_command_in_the_loaders_block_is_caught(self):
        def edit(k):
            k["enums"]["msg_type"][0x75] = {"id": "fw_extra", "doc": "x", "-answered-by": "loader"}
        self.assertTrue(any("fw_extra" in e for e in self._errors(self._edited(edit))))

    def test_a_changed_loader_magic_is_caught(self):
        ksy = self._edited(lambda k: k["types"]["enter_loader"]["seq"][0].update(contents=[0, 0, 0, 0]))
        self.assertTrue(any("magic of enter_loader" in e for e in self._errors(ksy)))

    def test_a_loader_ready_that_carries_mcu_or_caps_is_caught(self):
        for field in ("mcu", "caps"):
            def edit(k, field=field):
                next(f for f in k["types"]["ready"]["seq"] if f["id"] == field).pop("if")
            with self.subTest(field):
                self.assertTrue(any(f"ready.{field} must be there" in e for e in self._errors(self._edited(edit))))

    def test_the_applications_ready_after_the_marker_is_not_frozen(self):
        def edit(k):
            next(f for f in k["types"]["ready"]["seq"] if f["id"] == "mcu")["type"] = "u4"
            k["types"]["device_caps"]["seq"].append({"id": "more", "type": "b8"})
        self.assertEqual(self._errors(self._edited(edit)), [])

    def test_a_changed_reply_limit_range_is_caught(self):
        ksy = self._edited(lambda k: k["meta"]["-loader"].update(max_reply_ms=[1, 60000]))
        self.assertTrue(any("max_reply_ms must stay" in e for e in self._errors(ksy)))

    def test_a_moved_loader_info_id_is_caught(self):
        with mock.patch.dict(bridle.INFO_ID, {"max_reply_ms": 0x20}):
            self.assertTrue(any("max_reply_ms" in e for e in self._errors()))

    def test_an_expected_offset_for_every_error_is_caught(self):
        def edit(k):
            next(f for f in k["types"]["error"]["seq"] if f["id"] == "expected_offset").pop("if")
        self.assertTrue(any("expected_offset" in e for e in self._errors(self._edited(edit))))

    def test_a_changed_info_value_layout_is_caught(self):
        def edit(k):
            value = next(f for f in k["types"]["info_tlv"]["seq"] if f["id"] == "value")
            value["type"]["cases"]["info_id::app_proto"] = "u1_value"
        self.assertTrue(any("info app_proto" in e for e in self._errors(self._edited(edit))))

    def test_a_wider_info_length_is_caught(self):
        def edit(k):
            next(f for f in k["types"]["info_tlv"]["seq"] if f["id"] == "len")["type"] = "u2"
        self.assertTrue(any("info_tlv must stay" in e for e in self._errors(self._edited(edit))))

    def test_a_changed_role_is_caught(self):
        ksy = self._edited(lambda k: k["enums"]["msg_type"][0x70].update({"-answered-by": "loader"}))
        self.assertTrue(any("enter_loader must stay answered by application" in e for e in self._errors(ksy)))

    def test_a_loader_only_command_outside_the_block_is_caught(self):
        def edit(k):
            k["enums"]["msg_type"][0x20] = {"id": "fw_extra", "doc": "x", "-answered-by": "loader"}
        self.assertTrue(any("must lie in the loader's block" in e for e in self._errors(self._edited(edit))))


class Migration(unittest.TestCase):
    """Every protocol release ships its migration step, or declares that none is possible (SPECIFICATION.md §10.5)."""

    def _errors(self, meta: dict | None = None, steps: dict | None = None) -> list[str]:
        from bridle import migrate

        ksy = copy.deepcopy(bridle.KSY)
        ksy["meta"].update(meta or {})
        for key in [k for k, v in (meta or {}).items() if v is None]:
            del ksy["meta"][key]
        errors: list[str] = []
        with mock.patch.object(bridle, "KSY", ksy), mock.patch.object(migrate, "STEPS", steps or migrate.STEPS):
            check_spec.check_migration(errors)
        return errors

    def _fn(self, recording):
        pass

    def test_the_package_passes(self):
        self.assertEqual(self._errors(), [])

    def test_neither_key_is_caught(self):
        self.assertTrue(any("exactly one" in e for e in self._errors({"-migration-from": None})))

    def test_both_keys_are_caught(self):
        self.assertTrue(any("exactly one" in e for e in self._errors({"-migration": "none"})))

    def test_a_declared_step_that_is_not_registered_is_caught(self):
        errors = self._errors({"-migration-from": "0.4"})
        self.assertTrue(any("needs exactly the step 0.4->" in e for e in errors), errors)

    def test_a_registered_step_the_meta_does_not_name_is_caught(self):
        version = bridle.PROTO_VERSION
        steps = {("0.4", version): self._fn, ("0.5", version): self._fn}
        self.assertTrue(any("needs exactly the step" in e for e in self._errors(steps=steps)))

    def test_none_needs_a_reason_and_no_step(self):
        meta = {"-migration-from": None, "-migration": "none"}
        errors = self._errors(meta)
        self.assertTrue(any("-migration-reason" in e for e in errors), errors)
        self.assertTrue(any("registers a step" in e for e in errors), errors)
        steps = {("0.1", "0.2"): self._fn}
        self.assertEqual(self._errors({**meta, "-migration-reason": "the layout of 0.5 cannot be mapped"}, steps), [])

    def test_a_step_that_goes_backwards_or_past_the_protocol_is_caught(self):
        version = bridle.PROTO_VERSION
        major, minor = version.split(".")
        for pair in ((version, f"{major}.{int(minor) - 1}"), ("0.1", f"{major}.{int(minor) + 1}")):
            steps = {(f"{major}.{int(minor) - 1}", version): self._fn, pair: self._fn}
            self.assertTrue(any("must go forward" in e for e in self._errors(steps=steps)), pair)

    def test_a_rule_newer_than_the_protocol_is_caught(self):
        from bridle import session

        with mock.patch.dict(session.RULE_SINCE, {"heartbeat": "9.9"}):
            self.assertTrue(any("heartbeat is since 9.9" in e for e in self._errors()))


class ConformanceList(unittest.TestCase):
    def _errors(self, data: dict) -> list[str]:
        errors: list[str] = []
        real = check_spec.yaml.safe_load
        schema_path = str(check_spec.SPEC / "conformance.schema.yaml")

        def load(text, *args, **kwargs):
            return data if "checks:" in str(text)[:2000] and "$schema" not in str(text) else real(text)

        with mock.patch.object(check_spec.yaml, "safe_load", side_effect=load):
            check_spec.check_conformance_list(errors)
        return errors

    def test_the_committed_list_passes(self):
        data = check_spec.yaml.safe_load((check_spec.SPEC / "conformance.yaml").read_text())
        self.assertEqual(self._errors(data), [])

    def test_a_check_listed_twice_is_caught(self):
        data = check_spec.yaml.safe_load((check_spec.SPEC / "conformance.yaml").read_text())
        data["checks"].append(dict(data["checks"][0]))
        self.assertTrue(any("more than once" in e for e in self._errors(data)))

    def test_a_check_without_a_criterion_is_caught(self):
        data = check_spec.yaml.safe_load((check_spec.SPEC / "conformance.yaml").read_text())
        del data["checks"][0]["criterion"]
        self.assertTrue(any("conformance.yaml" in e for e in self._errors(data)))


class GfskScenarios(unittest.TestCase):
    """The consistency guards for `gfsk_raw` scenarios fail on the edits they exist to catch."""

    def setUp(self):
        self.data = check_spec.yaml.safe_load((check_spec.SPEC / "scenarios.yaml").read_text())

    def _scenario(self, name: str) -> dict:
        return next(sc for sc in self.data["scenarios"] if sc["name"] == name)

    def _errors(self) -> list[str]:
        errors: list[str] = []
        check_spec.check_scenarios(errors, self.data)
        return errors

    def _first(self, name: str, key: str) -> dict:
        return next(st for st in self._scenario(name)["steps"] if key in st)

    def test_package_passes(self):
        self.assertEqual(self._errors(), [])

    def test_a_wrong_sync_word_is_caught(self):
        self._first("gfsk_tx_long_preamble", "expect_air")["expect_air"]["sync_hex"] = "57fd98"
        self.assertTrue(any("configured sync_word" in e for e in self._errors()))

    def test_a_payload_that_was_not_sent_is_caught(self):
        self._first("gfsk_tx_long_preamble", "expect_air")["expect_air"]["payload_hex"] = "00"
        self.assertTrue(any("payload_hex" in e for e in self._errors()))

    def test_a_preamble_the_tx_did_not_ask_for_is_caught(self):
        self._first("gfsk_tx_long_preamble", "expect_air")["expect_air"]["preamble_bytes"] = 512
        self.assertTrue(any("preamble_bytes" in e for e in self._errors()))

    def test_a_default_preamble_is_the_profiles_standard_one(self):
        sc = self._scenario("gfsk_cca_busy_and_clear")
        next(st for st in sc["steps"] if "expect_air" in st)["expect_air"]["preamble_bytes"] = 16
        self.assertTrue(any("preamble_bytes" in e for e in self._errors()))

    def test_a_tx_done_before_the_frame_could_end_is_caught(self):
        done = next(st for st in self._scenario("gfsk_tx_long_preamble")["steps"]
                    if st.get("expect", {}).get("msg_type") == "tx_done")
        done["t_us"] = 100_000  # a 1024-byte preamble alone takes 213 ms
        self.assertTrue(any("airtime" in e for e in self._errors()))

    def test_a_wrong_air_frame_time_is_caught(self):
        self._first("gfsk_scan_catches_long_preamble", "air")["air"]["sync_us"] += 5
        self.assertTrue(any("sync_us" in e for e in self._errors()))

    def test_an_expect_air_without_a_tx_is_caught(self):
        sc = self._scenario("gfsk_tx_long_preamble")
        sc["steps"] = [st for st in sc["steps"] if st.get("host", {}).get("msg_type") != "tx"]
        self.assertTrue(any("tx that causes it" in e for e in self._errors()))

    def test_an_out_of_range_detail_that_is_no_field_of_the_command_is_caught(self):
        step = next(st for st in self._scenario("rx_scan_refused_keeps_receive_state")["steps"]
                    if st.get("expect", {}).get("msg_type") == "error")
        step["expect"]["fields"]["detail"] = 99
        self.assertTrue(any("detail 99 is no field index of rx_scan" in e for e in self._errors()))

    def test_a_start_bound_scenario_whose_frame_is_not_at_the_bound_is_caught(self):
        for name in ("rx_on_listens_within_the_start_bound", "gfsk_rx_on_listens_within_the_start_bound"):
            with self.subTest(name):
                self._first(name, "air")["t_us"] += 1
                self.assertTrue(any(name in e and "start latency" in e for e in self._errors()))
                self._first(name, "air")["t_us"] -= 1

    def _with_rssi_bound(self, us):
        ksy = copy.deepcopy(bridle.KSY)
        for entry in ksy["enums"]["phy_profile"].values():
            entry["-get-rssi-reply-us"] = us
        return mock.patch.object(bridle, "KSY", ksy)

    def test_an_rssi_deadline_shorter_than_a_stated_reply_bound_is_caught(self):
        for name in ("get_rssi_behind_a_waiting_retune_is_busy", "gfsk_get_rssi_behind_a_waiting_scan_is_busy",
                     "a_later_command_replaces_one_that_waits"):
            with self.subTest(name), self._with_rssi_bound(10_000):
                self.assertTrue(any(name in e and "reply bound" in e for e in self._errors()))

    def test_rssi_deadlines_hold_a_bound_up_to_them_and_a_pending_one(self):
        # 2000 µs is the shortest rssi deadline: a measured bound up to it goes in without a scenario edit.
        for us in (2000, bridle.RSSI_REPLY_PENDING):
            with self.subTest(us), self._with_rssi_bound(us):
                self.assertEqual(self._errors(), [])

    def test_a_one_profile_requirement_is_refused_by_the_schema(self):
        self._scenario("single_radio_activity")["requires_profiles"] = ["gfsk_raw"]
        with self.assertRaises(check_spec.jsonschema.ValidationError):
            self._errors()


class Structure(unittest.TestCase):
    """The message-range, reply, profile and string-bound guards of check_structure() fail on the edits they exist to catch."""

    def _errors(self, ksy=None, **patches) -> list[str]:
        errors: list[str] = []
        with mock.patch.object(bridle, "KSY", ksy or bridle.KSY):
            for name, value in patches.items():
                stack_patch = mock.patch.object(bridle, name, value)
                stack_patch.start()
                self.addCleanup(stack_patch.stop)
            check_spec.check_structure(errors)
        return errors

    def _mutated(self, edit) -> dict:
        ksy = copy.deepcopy(bridle.KSY)
        edit(ksy)
        return ksy

    def _entry(self, ksy: dict, enum: str, name: str) -> dict:
        return next(e for e in ksy["enums"][enum].values() if e["id"] == name)

    def test_package_passes(self):
        self.assertEqual(self._errors(), [])

    def test_a_reply_outside_the_reply_range_is_caught(self):
        with mock.patch.dict(bridle.MSG_TYPE, {"ack": 0xC5}):
            self.assertTrue(any("ack" in e and "outside the reply range" in e for e in self._errors()))

    def test_an_event_inside_the_reply_range_is_caught(self):
        with mock.patch.dict(bridle.MSG_TYPE, {"log": 0x8F}):
            self.assertTrue(any("log" in e and "must start with cmd_seq" in e for e in self._errors()))

    def test_a_command_without_replies_is_caught(self):
        ksy = self._mutated(lambda k: self._entry(k, "msg_type", "idle").pop("-replies"))
        self.assertTrue(any("idle has no -replies" in e for e in self._errors(ksy)))

    def test_a_reply_that_is_not_a_reply_is_caught(self):
        ksy = self._mutated(lambda k: self._entry(k, "msg_type", "idle").update({"-replies": ["rx_frame"]}))
        self.assertTrue(any("idle" in e and "not a reply" in e for e in self._errors(ksy)))

    def test_a_profile_without_its_keys_is_caught(self):
        for key in ("-events", "-then-rx-turnaround-us", "-rx-on-latency-us", "-tx-latency-us", "-preamble"):
            with self.subTest(key):
                ksy = self._mutated(lambda k: self._entry(k, "phy_profile", "gfsk_raw").pop(key))
                self.assertTrue(any("gfsk_raw lacks " + key in e for e in self._errors(ksy)))

    def test_an_events_entry_that_does_not_resolve_is_caught(self):
        for bad in ("rx.fine", "rx_start", "hello", "nothing.sync"):
            with self.subTest(bad):
                ksy = self._mutated(lambda k: self._entry(k, "phy_profile", "gfsk_raw")["-events"].append(bad))
                self.assertTrue(any(repr(bad) in e and "does not resolve" in e for e in self._errors(ksy)))

    def test_a_retired_code_that_appears_in_its_enum_is_caught(self):
        self.assertTrue(any("retired msg_type 0x01" in e for e in self._errors(RETIRED_MSG_TYPES={0x01})))

    def test_a_retired_param_id_that_appears_in_its_enum_is_caught(self):
        self.assertTrue(any("retired param_id 0x03" in e for e in self._errors(RETIRED_PARAM_IDS={0x03})))

    def test_retired_capability_bits_must_be_the_placeholders_of_the_flags_type(self):
        for bits in ({4}, {4, 5, 6}, set()):
            with self.subTest(bits):
                self.assertTrue(any("placeholders of radio_caps" in e for e in self._errors(RETIRED_RADIO_CAP_BITS=bits)))

    def test_a_profile_without_its_get_rssi_reply_bound_is_caught(self):
        ksy = self._mutated(lambda k: self._entry(k, "phy_profile", "gfsk_raw").pop("-get-rssi-reply-us"))
        self.assertTrue(any("gfsk_raw lacks -get-rssi-reply-us" in e for e in self._errors(ksy)))

    def test_a_get_rssi_reply_bound_is_a_positive_figure_or_pending(self):
        for bad in (0, -5, 1.5, "soon", None, True):
            with self.subTest(bad):
                ksy = self._mutated(lambda k: self._entry(k, "phy_profile", "gfsk_raw").update({"-get-rssi-reply-us": bad}))
                self.assertTrue(any("-get-rssi-reply-us must be" in e for e in self._errors(ksy)))
        for good in (400, bridle.RSSI_REPLY_PENDING):
            with self.subTest(good):
                ksy = self._mutated(lambda k: self._entry(k, "phy_profile", "gfsk_raw").update({"-get-rssi-reply-us": good}))
                self.assertEqual(self._errors(ksy), [])

    def test_a_string_without_its_bound_is_caught(self):
        ksy = self._mutated(lambda k: self._entry(k, "info_id", "board").pop("-max-bytes"))
        self.assertTrue(any("board must state its -max-bytes" in e for e in self._errors(ksy)))

    def test_strings_too_long_for_one_ready_are_caught(self):
        ksy = self._mutated(lambda k: self._entry(k, "info_id", "board").update({"-max-bytes": 200}))
        self.assertTrue(any("over the 251-byte body" in e for e in self._errors(ksy)))

    def test_a_reply_without_a_body_type_is_caught(self):
        ksy = self._mutated(lambda k: k["seq"][2]["type"]["cases"].pop("msg_type::rssi"))
        self.assertTrue(any("rssi" in e and "has no body type" in e for e in self._errors(ksy)))

    def test_a_command_with_two_replies_is_caught(self):
        ksy = self._mutated(lambda k: self._entry(k, "msg_type", "idle").update({"-replies": ["ack", "rssi"]}))
        self.assertTrue(any("idle names 2 replies" in e for e in self._errors(ksy)))

    def test_replies_on_something_that_is_not_a_command_are_caught(self):
        ksy = self._mutated(lambda k: self._entry(k, "msg_type", "rssi").update({"-replies": ["ack"]}))
        self.assertTrue(any("rssi: -replies belongs to commands only" in e for e in self._errors(ksy)))

    def test_a_start_latency_of_the_wrong_shape_is_caught(self):
        ksy = self._mutated(lambda k: self._entry(k, "phy_profile", "gfsk_raw").update({"-tx-latency-us": {"plain": 1000}}))
        self.assertTrue(any("-tx-latency-us must be {plain, cca}" in e for e in self._errors(ksy)))


class ScenarioSchemaProfiles(unittest.TestCase):
    def test_a_profile_list_that_drifts_from_the_ksy_is_caught(self):
        ksy = copy.deepcopy(bridle.KSY)
        ksy["enums"]["phy_profile"][2] = {"id": "lora", "doc": "x", "-events": [], "-then-rx-turnaround-us": 1,
                                          "-preamble": {"standard_bytes": 1, "per_packet": False}}
        errors: list[str] = []
        with mock.patch.object(bridle, "KSY", ksy):
            check_spec.check_scenarios(errors)
        self.assertTrue(any("lists" in e and "lora" in e for e in errors), errors)


class Framing(unittest.TestCase):
    def test_every_invalid_vector_is_rejected(self):
        for vec in bridle.build_vectors()["vectors"]:
            if vec["valid"]:
                continue
            wire = bytes.fromhex(vec["wire_hex"]).rstrip(b"\x00")
            with self.subTest(vec["name"]), self.assertRaises(ValueError):
                bridle.deframe(wire)

    def test_frame_round_trip(self):
        _, wire = bridle.frame(bridle.MSG_TYPE["log"], 7, b"\x03\x00\x00ok")
        self.assertEqual(bridle.deframe(wire[:-1]), (bridle.MSG_TYPE["log"], 7, b"\x03\x00\x00ok"))


if __name__ == "__main__":
    unittest.main()
