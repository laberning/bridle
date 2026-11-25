"""The release check refuses an incomplete conformance list (tools/conformance_list.py)."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

import conformance_list

IDS = ["C1", "F10"]


ROWS = "| C1 | hardware | |\n| F10 | simulator | cannot run on the bench |\n"


def _list(rows: str = ROWS, head: str = "Version: 1.2.3\nDate: 2026-11-25\n") -> str:
    return f"# Conformance\n\n## Some port\n\n{head}\n| Check | Level | Reason |\n|---|---|---|\n{rows}"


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
        errors = conformance_list.list_errors(_list("| C1 | hardware | |\n| F10 | simulator | a | b |\n"), IDS)
        self.assertEqual(len(errors), 2)
        self.assertIn("the row of F10 has 4 cells", errors[0])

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
