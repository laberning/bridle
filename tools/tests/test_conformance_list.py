"""The release check refuses an incomplete conformance list (tools/conformance_list.py)."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import conformance_list

IDS = ["C1", "F10"]
RELEASE = conformance_list.release_version()


ROWS = "| C1 | hardware | |\n| F10 | simulator | cannot run on the bench |\n"


def _list(rows: str = ROWS, head: str = "Version: 1.2.3\nDate: 2026-11-25\n") -> str:
    return (f"# Conformance\n\nRelease: {RELEASE}\n\n## Some port\n\n{head}\n| Check | Level | Reason |\n|---|---|---|\n"
            f"{rows}")


class ConformanceListRelease(unittest.TestCase):
    def test_the_project_version_is_read_from_pyproject(self):
        self.assertRegex(RELEASE, r"^\d+\.\d+\.\d+$")

    def test_the_list_of_this_release_passes(self):
        self.assertEqual(conformance_list.release_errors(_list(), RELEASE), [])

    def test_a_missing_release_line_is_refused(self):
        text = _list().replace(f"Release: {RELEASE}\n", "")
        self.assertEqual(conformance_list.release_errors(text, "1.2.3"),
                         ["no 'Release: 1.2.3' line before the first port section: the list has to name the release "
                          "it belongs to"])

    def test_a_release_line_inside_a_port_section_does_not_count(self):
        text = "# Conformance\n\n## Some port\n\nRelease: 1.2.3\n"
        self.assertIn("no 'Release: 1.2.3' line", conformance_list.release_errors(text, "1.2.3")[0])

    def test_a_release_line_inside_a_section_with_any_heading_spacing_does_not_count(self):
        for heading in ("##  Some port", "##\tSome port"):
            with self.subTest(heading):
                text = f"# Conformance\n\n{heading}\n\nRelease: 1.2.3\n"
                self.assertIn("no 'Release: 1.2.3' line", conformance_list.release_errors(text, "1.2.3")[0])

    def test_crlf_and_surrounding_whitespace_are_accepted(self):
        self.assertEqual(conformance_list.release_errors("  Release:\t1.2.3 \r\n\r\n## P\r\n", "1.2.3"), [])

    def test_a_malformed_release_is_refused(self):
        for bad in ("1.2", "v1.2.3", "1.2.3-rc1", "latest", ""):
            with self.subTest(bad):
                errors = conformance_list.release_errors(f"Release: {bad}\n\n## P\n", "1.2.3")
                self.assertEqual(len(errors), 1)
                self.assertIn("not a version written major.minor.patch", errors[0])

    def test_another_release_is_refused(self):
        self.assertEqual(conformance_list.release_errors("Release: 1.2.2\n\n## P\n", "1.2.3"),
                         ["the list belongs to release 1.2.2, but the project version is 1.2.3: write the list for "
                          "this release"])

    def test_a_repeated_release_line_is_refused(self):
        self.assertEqual(conformance_list.release_errors("Release: 1.2.3\nRelease: 1.2.3\n\n## P\n", "1.2.3"),
                         ["more than one 'Release:' line"])


class ConformanceListShape(unittest.TestCase):
    def test_a_complete_list_passes(self):
        self.assertEqual(conformance_list.list_errors(_list(), IDS), [])

    def test_a_not_passed_row_with_a_reason_passes(self):
        self.assertEqual(conformance_list.list_errors(_list("| C1 | hardware | |\n| F10 | not passed | no carrier |\n"), IDS), [])

    def test_the_real_check_ids_are_the_default(self):
        errors = conformance_list.list_errors(_list())
        self.assertTrue(any("no row for" in e for e in errors))

    def test_no_port_is_refused(self):
        self.assertEqual(len(conformance_list.list_errors("# Conformance\n", IDS)), 1)

    def test_a_missing_check_is_refused(self):
        errors = conformance_list.list_errors(_list("| C1 | hardware | |\n"), IDS)
        self.assertEqual(errors, ["port 'Some port': no row for F10"])

    def test_a_missing_level_is_refused(self):
        errors = conformance_list.list_errors(_list("| C1 | hardware | |\n| F10 | | |\n"), IDS)
        self.assertIn("level ''", errors[0])

    def test_an_unknown_level_is_refused(self):
        errors = conformance_list.list_errors(_list("| C1 | hardware | |\n| F10 | skipped | why |\n"), IDS)
        self.assertIn("level 'skipped'", errors[0])

    def test_a_simulator_row_without_a_reason_is_refused(self):
        errors = conformance_list.list_errors(_list("| C1 | hardware | |\n| F10 | simulator | |\n"), IDS)
        self.assertEqual(errors, ["port 'Some port': F10 is 'simulator' without a reason"])

    def test_a_not_passed_row_without_a_reason_is_refused(self):
        errors = conformance_list.list_errors(_list("| C1 | not passed | |\n| F10 | hardware | |\n"), IDS)
        self.assertEqual(errors, ["port 'Some port': C1 is 'not passed' without a reason"])

    def test_a_not_applicable_row_naming_the_missing_capability_passes(self):
        rows = "| C1 | hardware | |\n| F10 | not applicable | the port has no gfsk_raw radio |\n"
        self.assertEqual(conformance_list.list_errors(_list(rows), IDS), [])

    def test_a_not_applicable_row_without_a_reason_is_refused(self):
        errors = conformance_list.list_errors(_list("| C1 | hardware | |\n| F10 | not applicable | |\n"), IDS)
        self.assertEqual(errors, ["port 'Some port': F10 is 'not applicable' without a reason"])

    def test_a_not_applicable_reason_that_names_no_needed_capability_is_refused(self):
        for reason in ("not on this bench", "the port has no 802.15.4 radio", "no gfsk_raw"):
            with self.subTest(reason):
                errors = conformance_list.list_errors(_list(f"| C1 | hardware | |\n| F10 | not applicable | {reason} |\n"),
                                                      IDS)
                self.assertEqual(errors, ["port 'Some port': F10 is 'not applicable' with a reason that names none of "
                                          "the capabilities it needs (gfsk_raw radio)"])

    def test_a_check_that_needs_no_capability_is_never_not_applicable(self):
        errors = conformance_list.list_errors(_list("| C1 | not applicable | the port has no gfsk_raw radio |\n"
                                                    "| F10 | hardware | |\n"), IDS)
        self.assertEqual(errors, ["port 'Some port': C1 is 'not applicable', but the check needs no capability a "
                                  "port could lack"])

    def test_the_needed_capabilities_come_from_the_checks(self):
        from bridle import bridle
        needs = conformance_list.requirements(bridle.conformance_checks())
        self.assertEqual(needs["C1"], [])
        self.assertEqual(needs["C2"], ["802.15.4 radio"])
        self.assertEqual(needs["F8"], ["gfsk_raw radio", "cca"])
        self.assertEqual(needs["C14"], ["usb_cdc"])
        self.assertEqual(needs["C18"], ["concurrent_radios", "one radio"])

    def test_a_capability_counts_only_as_a_whole_word(self):
        rows = "| C1 | hardware | |\n| F10 | hardware | |\n| C15 | not applicable | the radio refuses occasional checks |\n"
        errors = conformance_list.list_errors(_list(rows), IDS + ["C15"])
        self.assertEqual(len(errors), 1)
        self.assertIn("C15 is 'not applicable' with a reason that names none", errors[0])
        rows = rows.replace("refuses occasional checks", "has no cap cca")
        self.assertEqual(conformance_list.list_errors(_list(rows), IDS + ["C15"]), [])

    def test_a_capability_is_named_with_backticks_and_any_spacing(self):
        for reason in ("the port has no `gfsk_raw` radio", "no GFSK_RAW  radio", "no gfsk_raw\tradio"):
            with self.subTest(reason):
                rows = f"| C1 | hardware | |\n| F10 | not applicable | {reason} |\n"
                self.assertEqual(conformance_list.list_errors(_list(rows), IDS), [])

    def test_a_term_is_not_named_inside_a_longer_word(self):
        for reason, term in (("no gfsk_raw radios", "gfsk_raw radio"), ("no xgfsk_raw radio", "gfsk_raw radio"),
                             ("no concurrent_radios_x", "concurrent_radios"), ("only one radio", "one radio")):
            with self.subTest(reason):
                self.assertEqual(conformance_list.names_term(reason, term), reason == "only one radio")

    def test_a_missing_version_or_date_is_refused(self):
        self.assertIn("Version", conformance_list.list_errors(_list(head="Date: 2026-11-25\n"), IDS)[0])
        self.assertIn("Date", conformance_list.list_errors(_list(head="Version: 1\nDate: yesterday\n"), IDS)[0])

    def test_an_unknown_or_repeated_check_is_refused(self):
        errors = conformance_list.list_errors(_list(ROWS + "| C1 | hardware | |\n| X9 | hardware | |\n"), IDS)
        self.assertEqual(sorted(errors), ["port 'Some port': C1 is listed more than once",
                                          "port 'Some port': X9 is not a conformance check"])

    def test_a_date_in_another_iso_form_is_refused(self):
        for date in ("20261125", "2026-W48-3", "2026-02-30"):
            with self.subTest(date):
                errors = conformance_list.list_errors(_list(head=f"Version: 1\nDate: {date}\n"), IDS)
                self.assertEqual(errors, ["port 'Some port': no 'Date:' line with the date of the runs as YYYY-MM-DD"])

    def test_the_table_is_read_as_markdown_reads_it(self):
        for what, rows in (("extra spaces", "|  C1  |   hardware |   |\n|F10|simulator|why|\n"),
                           ("no closing pipe, no empty last cell", "| C1 | hardware\n| F10 | simulator | why\n"),
                           ("indented rows", "  | C1 | hardware | |\n  | F10 | simulator | why |\n"),
                           ("an escaped pipe in a reason", "| C1 | hardware | |\n| F10 | simulator | a \\| b |\n")):
            with self.subTest(what):
                self.assertEqual(conformance_list.list_errors(_list(rows, "Version: 1\nDate: 2026-11-25\nSetup:\n"),
                                                              IDS), [])

    def test_a_reason_with_a_bare_pipe_is_refused_not_cut(self):
        # One bare pipe puts the rest of the reason into Runs, which is then not a count; two make too many cells.
        errors = conformance_list.list_errors(_list("| C1 | hardware | |\n| F10 | simulator | a | b |\n"), IDS)
        self.assertEqual(errors, ["port 'Some port': F10 has Runs 'b', expected <passed>/<made>, e.g. 9/14"])
        errors = conformance_list.list_errors(_list("| C1 | hardware | |\n| F10 | simulator | a | b | c |\n"), IDS)
        self.assertEqual(len(errors), 2)
        self.assertIn("the row of F10 has 5 cells", errors[0])

    def test_a_runs_count_is_optional_and_read_as_passed_of_made(self):
        rows = "| C1 | hardware | | 9/14 |\n| F10 | simulator | cannot run on the bench | |\n"
        self.assertEqual(conformance_list.list_errors(_list(rows), IDS), [])
        self.assertEqual(conformance_list.runs_of(" 9/14 "), (9, 14))
        self.assertIsNone(conformance_list.runs_of(""))

    def test_a_malformed_runs_count_is_refused(self):
        for runs in ("9 of 14", "9/", "/14", "9/14 runs", "x"):
            with self.subTest(runs):
                errors = conformance_list.list_errors(_list(f"| C1 | hardware | | {runs} |\n| F10 | hardware | |\n"),
                                                      IDS)
                self.assertEqual(errors, [f"port 'Some port': C1 has Runs '{runs}', expected <passed>/<made>, "
                                          "e.g. 9/14"])

    def test_more_passed_than_made_or_no_run_made_is_refused(self):
        for runs in ("15/14", "0/0"):
            with self.subTest(runs):
                errors = conformance_list.list_errors(_list(f"| C1 | hardware | | {runs} |\n| F10 | hardware | |\n"),
                                                      IDS)
                self.assertEqual(errors, [f"port 'Some port': C1 has Runs {runs}: at least one run made, and no more "
                                          "passed than made"])

    def test_hardware_with_no_passed_run_is_refused(self):
        errors = conformance_list.list_errors(_list("| C1 | hardware | | 0/5 |\n| F10 | hardware | |\n"), IDS)
        self.assertEqual(errors, ["port 'Some port': C1 is 'hardware', but its Runs 0/5 say no run passed"])
        rows = "| C1 | not passed | every run failed | 0/5 |\n| F10 | hardware | |\n"
        self.assertEqual(conformance_list.list_errors(_list(rows), IDS), [])

    def test_only_passed_rows_are_named_as_passed_with_failed_runs(self):
        text = _list("| C1 | not passed | every run but two failed | 2/5 |\n| F10 | simulator | no bench | 3/4 |\n")
        self.assertEqual(conformance_list.failed_runs_rows(text), [("Some port", "F10", 3, 4)])

    def test_rows_with_failed_runs_are_named_with_their_counts(self):
        text = _list("| C1 | hardware | lost frames | 9/14 |\n| F10 | hardware | | 10/10 |\n")
        self.assertEqual(conformance_list.failed_runs_rows(text), [("Some port", "C1", 9, 14)])
        self.assertIn("passed with failed runs:\nSome port: C1: 9/14 runs passed",
                      conformance_list.not_passed_report(text))
        self.assertIn("passed with failed runs: none", conformance_list.not_passed_report(_list()))

    def test_a_port_with_two_sections_is_refused(self):
        errors = conformance_list.list_errors(_list() + "\n## Some port\n", IDS)
        self.assertIn("port 'Some port' has more than one section", errors)

    def test_every_port_is_checked(self):
        text = _list() + "\n## Other port\n\nVersion: 2\nDate: 2026-11-25\n\n| C1 | hardware | |\n"
        self.assertEqual(conformance_list.list_errors(text, IDS), ["port 'Other port': no row for F10"])


class ConformanceListFile(unittest.TestCase):
    def _run(self, path: Path) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            code = conformance_list.main(["conformance_list.py", str(path)])
        return code, out.getvalue(), err.getvalue()

    def _main(self, path: Path) -> tuple[int, str]:
        code, _, err = self._run(path)
        return code, err

    def test_every_not_passed_row_is_printed_and_the_list_still_passes(self):
        from bridle import bridle
        ids = [c["id"] for c in bridle.conformance_checks()]
        one = "".join(f"| {i} | {'not passed' if i == ids[0] else 'hardware'} | {'no carrier' if i == ids[0] else ''} |\n"
                      for i in ids)
        two = "".join(f"| {i} | {'not passed' if i == ids[-1] else 'hardware'} | {'no second radio' if i == ids[-1] else ''} |\n"
                      for i in ids)
        text = _list(one) + "\n## Other port\n\nVersion: 2\nDate: 2026-11-25\n\n| Check | Level | Reason |\n|---|---|---|\n" + two
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CONFORMANCE.md"
            path.write_text(text)
            code, out, err = self._run(path)
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"not passed:\nSome port: {ids[0]}: no carrier\nOther port: {ids[-1]}: no second radio\n", out)

    def test_not_applicable_rows_are_printed_apart_from_the_not_passed_ones(self):
        from bridle import bridle
        ids = [c["id"] for c in bridle.conformance_checks()]
        rows = "".join(f"| {i} | {'not applicable' if i == 'F10' else 'hardware'} | "
                       f"{'the port has no gfsk_raw radio' if i == 'F10' else ''} |\n" for i in ids)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CONFORMANCE.md"
            path.write_text(_list(rows))
            code, out, err = self._run(path)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("not passed: none\nnot applicable:\nSome port: F10: the port has no gfsk_raw radio\n", out)

    def test_none_is_printed_when_every_check_passed(self):
        from bridle import bridle
        rows = "".join(f"| {c['id']} | hardware | |\n" for c in bridle.conformance_checks())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CONFORMANCE.md"
            path.write_text(_list(rows))
            code, out, _ = self._run(path)
        self.assertEqual(code, 0)
        self.assertIn("not passed: none\n", out)
        self.assertNotIn("not passed:\n", out)

    def test_a_file_of_another_release_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CONFORMANCE.md"
            path.write_text(_list().replace(f"Release: {RELEASE}", "Release: 0.0.1"))
            code, err = self._main(path)
        self.assertEqual(code, 2)
        self.assertIn("belongs to release 0.0.1", err)

    def test_the_file_is_compared_with_the_project_version(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(conformance_list, "release_version",
                                                                     return_value="9.9.9"):
            path = Path(tmp) / "CONFORMANCE.md"
            path.write_text(_list())
            code, err = self._main(path)
        self.assertEqual(code, 2)
        self.assertIn(f"belongs to release {RELEASE}, but the project version is 9.9.9", err)

    def test_a_file_without_a_release_line_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CONFORMANCE.md"
            path.write_text(_list().replace(f"Release: {RELEASE}\n", ""))
            code, err = self._main(path)
        self.assertEqual(code, 2)
        self.assertIn("no 'Release:", err)

    def test_a_missing_file_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, err = self._main(Path(tmp) / "CONFORMANCE.md")
        self.assertEqual(code, 2)
        self.assertIn("does not exist", err)

    def test_a_file_covering_every_real_check_passes(self):
        from bridle import bridle
        rows = "".join(f"| {c['id']} | hardware | |\n" for c in bridle.conformance_checks())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CONFORMANCE.md"
            path.write_text(_list(rows))
            self.assertEqual(self._main(path), (0, ""))

    def test_an_incomplete_file_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "CONFORMANCE.md"
            path.write_text(_list())
            code, err = self._main(path)
        self.assertEqual(code, 2)
        self.assertIn("no row for", err)


if __name__ == "__main__":
    unittest.main()
