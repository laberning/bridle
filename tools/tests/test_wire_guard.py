"""The wire guard (tools/wire_guard.py) in a throwaway git repository with a release tag."""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

import wire_guard

ROOT = Path(wire_guard.__file__).resolve().parent.parent
GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": "/dev/null"}


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=GIT_ENV)


class WireGuard(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        for name in wire_guard.INPUTS:
            shutil.copy(ROOT / name, self.repo / name)
        # The tag is the tree's own protocol version, so these tests hold for every release.
        self.version = str(yaml.safe_load((ROOT / "bridle.ksy").read_text())["meta"]["-protocol-version"])
        major, minor = self.version.split(".")
        self.next_version = f"{major}.{int(minor) + 1}"
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "release")

    def tearDown(self):
        self._tmp.cleanup()

    def tag(self):
        git(self.repo, "tag", "-a", f"bridle-v{self.version}.0", "-m", f"Bridle {self.version}.0")

    def run_guard(self) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = wire_guard.check(self.repo)
        return code, out.getvalue()

    def edit(self, name: str, change):
        path = self.repo / name
        data = yaml.safe_load(path.read_text())
        change(data)
        path.write_text(yaml.safe_dump(data, sort_keys=False, width=100000, allow_unicode=True))

    # === no tag, nothing changed ===

    def test_no_tag_skips(self):
        code, out = self.run_guard()
        self.assertEqual(code, 0)
        self.assertIn("no release tag", out)

    def test_an_unchanged_tree_passes(self):
        self.tag()
        code, out = self.run_guard()
        self.assertEqual(code, 0, out)
        self.assertIn("OK", out)

    # === wire changes fail ===

    def test_an_edited_vector_fails_and_names_it(self):
        self.tag()

        def change(data):
            vector = next(v for v in data["vectors"] if v["valid"])
            self.vector_name = vector["name"]
            vector["decoded_hex"] = vector["decoded_hex"][:-2] + ("00" if not vector["decoded_hex"].endswith("00") else "01")

        self.edit("vectors.yaml", change)
        code, out = self.run_guard()
        self.assertEqual(code, 1, out)
        self.assertIn(self.vector_name, out)

    def test_an_edited_enum_value_fails(self):
        self.tag()

        def change(data):
            enum = data["enums"]["error_code"]
            key = max(k for k in enum if isinstance(k, int))
            enum[key + 1] = {"id": "invented_for_the_test", "doc": "x"}

        self.edit("bridle.ksy", change)
        code, out = self.run_guard()
        self.assertEqual(code, 1, out)
        self.assertIn("bridle_protocol.h", out)

    def test_an_enum_entry_reads_the_same_with_and_without_its_description(self):
        """`0: {id: none, doc: ...}` and `0: none` are one entry: adding or dropping a description changes no byte."""
        self.tag()

        def change(data):
            for enum in data["enums"].values():
                for key, entry in enum.items():
                    if isinstance(entry, dict) and set(entry) <= {"id", "doc"}:
                        enum[key] = entry["id"]
                        self.changed = True
                    elif isinstance(entry, str):
                        enum[key] = {"id": entry, "doc": "a description"}
                        self.changed = True

        self.changed = False
        self.edit("bridle.ksy", change)
        self.assertTrue(self.changed, "the tree has an enum entry in one of the two forms")
        code, out = self.run_guard()
        self.assertEqual(code, 0, out)

    def test_a_renamed_enum_entry_fails_in_either_form(self):
        self.tag()
        for form in ({"id": "renamed_for_the_test", "doc": "x"}, "renamed_for_the_test"):
            with self.subTest(form=form):
                def change(data):
                    enum = data["enums"]["log_level"]
                    enum[next(iter(enum))] = form

                self.edit("bridle.ksy", change)
                code, out = self.run_guard()
                self.assertEqual(code, 1, out)
                self.assertIn("enums.log_level", out)

    def test_an_edited_gfsk_raw_scenario_step_fails(self):
        self.tag()

        def change(data):
            scenario = next(s for s in data["scenarios"] if s["profile"] == "gfsk_raw")
            self.scenario_name = scenario["name"]

            def bump(node):
                if isinstance(node, dict):
                    for key, value in node.items():
                        if isinstance(value, int) and not isinstance(value, bool) and key in ("t_us", "at"):
                            node[key] = value + 1
                            return True
                        if bump(value):
                            return True
                elif isinstance(node, list):
                    return any(bump(item) for item in node)
                return False

            self.assertTrue(bump(scenario["steps"]), "the scenario has a timed step")

        self.edit("scenarios.yaml", change)
        code, out = self.run_guard()
        self.assertEqual(code, 1, out)
        self.assertIn(self.scenario_name, out)

    # === editorial and version changes pass ===

    def test_an_edited_doc_string_passes(self):
        self.tag()

        def change(data):
            for entry in data["enums"]["error_code"].values():
                if isinstance(entry, dict) and "doc" in entry:
                    entry["doc"] = entry["doc"] + " Reworded."
                    return

        self.edit("bridle.ksy", change)
        code, out = self.run_guard()
        self.assertEqual(code, 0, out)

    def test_an_edited_scenario_description_passes(self):
        self.tag()
        self.edit("scenarios.yaml", lambda data: data["scenarios"][0].update(description="Reworded for readers."))
        code, out = self.run_guard()
        self.assertEqual(code, 0, out)

    def test_an_edited_reject_reason_passes(self):
        self.tag()

        def change(data):
            vector = next(v for v in data["vectors"] if not v["valid"])
            vector["reject_reason"] = vector["reject_reason"] + " (reworded)"

        self.edit("vectors.yaml", change)
        code, out = self.run_guard()
        self.assertEqual(code, 0, out)

    def test_edited_descriptive_meta_keys_pass(self):
        self.tag()

        def change(data):
            data["meta"]["title"] = data["meta"]["title"] + " (reworded)"
            data["meta"]["ks-version"] = "0.12"

        self.edit("bridle.ksy", change)
        code, out = self.run_guard()
        self.assertEqual(code, 0, out)

    def test_a_bumped_protocol_version_passes(self):
        self.tag()

        def change(data):
            data["meta"]["-protocol-version"] = self.next_version
            data["enums"]["error_code"][99] = {"id": "added_with_the_bump", "doc": "x"}

        self.edit("bridle.ksy", change)
        code, out = self.run_guard()
        self.assertEqual(code, 0, out)
        self.assertIn("bumped", out)

    # === what the headers do not show ===

    def test_a_renamed_enum_value_fails(self):
        self.tag()

        def change(data):
            entry = next(e for e in data["enums"]["error_code"].values() if isinstance(e, dict))
            entry["id"] = entry["id"] + "_renamed"

        self.edit("bridle.ksy", change)
        code, out = self.run_guard()
        self.assertEqual(code, 1, out)

    def test_a_changed_field_signedness_fails(self):
        self.tag()

        def change(data):
            def flip(node):
                if isinstance(node, dict):
                    if node.get("type") == "s1":
                        node["type"] = "u1"
                        return True
                    return any(flip(v) for v in node.values())
                if isinstance(node, list):
                    return any(flip(v) for v in node)
                return False

            self.assertTrue(flip(data["types"]), "the .ksy has a signed byte")

        self.edit("bridle.ksy", change)
        code, out = self.run_guard()
        self.assertEqual(code, 1, out)
        self.assertIn("bridle.ksy: `types.", out)

    def test_a_check_added_to_the_conformance_list_fails(self):
        shutil.copy(ROOT / "conformance.yaml", self.repo / "conformance.yaml")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "conformance")
        self.tag()

        def change(data):
            data["checks"].append({"id": "C99", "group": "common", "name": "Invented", "criterion": "x",
                                   "independent_confirmation": False})

        self.edit("conformance.yaml", change)
        code, out = self.run_guard()
        self.assertEqual(code, 1, out)
        self.assertIn("conformance.yaml", out)

    # === repositories the guard cannot trust ===

    def test_a_shallow_clone_fails(self):
        self.tag()
        shallow = Path(self._tmp.name + "-shallow")
        subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{self.repo}", str(shallow)], check=True,
                       capture_output=True, env=GIT_ENV)
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = wire_guard.check(shallow)
            self.assertEqual(code, 1, out.getvalue())
            self.assertIn("shallow", out.getvalue())
        finally:
            shutil.rmtree(shallow, ignore_errors=True)

    def test_a_directory_that_is_no_repository_fails(self):
        with tempfile.TemporaryDirectory() as plain:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = wire_guard.check(Path(plain))
            self.assertEqual(code, 1, out.getvalue())
            self.assertIn("not a git repository", out.getvalue())

    def test_tags_that_head_cannot_reach_fail(self):
        git(self.repo, "checkout", "-q", "-b", "other")
        (self.repo / "note.txt").write_text("x\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "other")
        self.tag()
        git(self.repo, "checkout", "-q", "main")
        code, out = self.run_guard()
        self.assertEqual(code, 1, out)
        self.assertIn("none is reachable", out)

    # === unreadable inputs ===

    def test_inputs_the_generators_cannot_read_fail_with_that_message(self):
        (self.repo / "bridle.ksy").write_text(f"meta: {{-protocol-version: '{self.version}'}}\nenums: not-a-mapping\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "broken")
        self.tag()
        shutil.copy(ROOT / "bridle.ksy", self.repo / "bridle.ksy")
        code, out = self.run_guard()
        self.assertEqual(code, 1, out)
        self.assertIn(f"cannot read the inputs of bridle-v{self.version}.0", out)


if __name__ == "__main__":
    unittest.main()
