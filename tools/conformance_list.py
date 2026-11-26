#!/usr/bin/env python3
"""Check the release's conformance list, release/CONFORMANCE.md (ADR 0012, CONTRIBUTING "Cutting a release").

The list is written by the release review. It names the release it belongs to once, before the first port section, and
has one section per port:

    Release: <major.minor.patch, the project version of pyproject.toml>

    ## <the port's public name>

    Version: <exact version or commit the runs used>
    Date: <YYYY-MM-DD of the runs>
    Setup: <optional: which reference radio and hooks, e.g. "reference radio: a second co-processor of the same port">

    | Check | Level | Reason |
    |---|---|---|
    | C1 | hardware | |
    | F10 | simulator | <why the check cannot run on hardware, or not on the bench of the release> |
    | F8 | not passed | <why> |

The Release line is required and must equal the project version in pyproject.toml, so a list left over from an earlier
release cannot pass for the next one. Every check of README section 11 (conformance.yaml) has one row per port. The
level is `hardware`, `simulator` or `not passed`; the last two need a reason. This tool verifies the shape only: whether a port really passed a check is
for the release review to decide, and no tool can. A row that is `not passed` does not fail the check; the tool
prints every one (`not passed:`, then `<port>: <check>: <reason>` lines, or `not passed: none`) so the review sees it.

Usage: conformance_list.py [FILE]          (default release/CONFORMANCE.md)
"""

from __future__ import annotations

import datetime
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

from bridle import bridle  # noqa: E402
from release import release_version  # noqa: E402

DEFAULT_PATH = ROOT / "release" / "CONFORMANCE.md"
LEVELS = ("hardware", "simulator", "not passed")
NEEDS_REASON = ("simulator", "not passed")


# A port section's heading, '## <port name>'; it also ends the preamble that carries the Release line.
PORT_HEADING = re.compile(r"##\s+(.+?)\s*$")


def release_errors(text: str, version: str) -> list[str]:
    """What is wrong with the list's 'Release: <major.minor.patch>' line, which stands before the first port section
    and has to name `version`; empty when it does."""
    preamble: list[str] = []
    for line in text.splitlines():
        if PORT_HEADING.match(line):
            break
        preamble.append(line)
    lines = [m.group(1) for line in preamble if (m := re.fullmatch(r"\s*Release:\s*(.*?)\s*", line))]
    if not lines:
        return [f"no 'Release: {version}' line before the first port section: the list has to name the release it "
                "belongs to"]
    if len(lines) > 1:
        return ["more than one 'Release:' line"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", lines[0]):
        return [f"'Release: {lines[0]}' is not a version written major.minor.patch (expected 'Release: {version}')"]
    if lines[0] != version:
        return [f"the list belongs to release {lines[0]}, but the project version is {version}: write the list for "
                "this release"]
    return []


def _cells(line: str) -> list[str]:
    """The cells of a table row (it starts with a pipe), as GitHub-flavoured Markdown reads them: the closing pipe is
    optional and `\\|` is a pipe inside a cell."""
    row = line.strip()[1:]
    row = row[:-1] if row.endswith("|") and not row.endswith("\\|") else row
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", row)]


def _is_date(text: str) -> bool:
    """A calendar date written YYYY-MM-DD (fromisoformat alone also takes 20261125 and 2026-W48-3)."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return False
    try:
        datetime.date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _rows(lines: list[str]):
    """The (check, level, reason) of every table row of a port's section; the header and rule rows and rows with too
    many cells are left out (the shape check reports those)."""
    for line in lines:
        if not line.lstrip().startswith("|"):
            continue
        cells = _cells(line)
        if cells[0] == "Check" or set(cells[0]) <= set("-: ") or len(cells) > 3:
            continue
        yield tuple(cells + [""] * (3 - len(cells)))  # a row may leave its last cells out


def _sections(text: str) -> tuple[dict[str, list[str]], list[str]]:
    """The lines of each '## <port>' section, and an error for every port named by more than one section."""
    ports: dict[str, list[str]] = {}
    repeated: list[str] = []
    current: list[str] | None = None
    for line in text.splitlines():
        if heading := PORT_HEADING.match(line):
            name = heading.group(1)
            if name in ports:
                repeated.append(f"port '{name}' has more than one section")
            current = ports.setdefault(name, [])
        elif current is not None:
            current.append(line)
    return ports, repeated


def not_passed_rows(text: str) -> list[tuple[str, str, str]]:
    """The (port, check, reason) of every row whose level is `not passed`, in the order of the list."""
    return [(name, check, reason) for name, lines in _sections(text)[0].items()
            for check, level, reason in _rows(lines) if level == "not passed"]


def _port_errors(name: str, lines: list[str], check_ids: list[str]) -> list[str]:
    """What is wrong with one port's section: its Version and Date lines and one row with a level per check."""
    where = f"port '{name}'"
    errors: list[str] = []
    header = {key: value.strip() for line in lines if (m := re.match(r"\s*(Version|Date|Setup):\s*(.*)", line))
              for key, value in [m.groups()]}
    if not header.get("Version"):
        errors.append(f"{where}: no 'Version:' line naming the exact version or commit")
    if not _is_date(header.get("Date", "")):
        errors.append(f"{where}: no 'Date:' line with the date of the runs as YYYY-MM-DD")
    levels: dict[str, tuple[str, str]] = {}
    for line in lines:
        if not line.lstrip().startswith("|"):
            continue
        cells = _cells(line)
        if cells[0] == "Check" or set(cells[0]) <= set("-: "):
            continue
        if len(cells) > 3:
            errors.append(f"{where}: the row of {cells[0]} has {len(cells)} cells, expected Check | Level | Reason "
                          "(write a pipe inside a reason as \\|)")
            continue
    for check, level, reason in _rows(lines):
        if check in levels:
            errors.append(f"{where}: {check} is listed more than once")
        elif check not in check_ids:
            errors.append(f"{where}: {check} is not a conformance check")
        levels[check] = (level, reason)
    for check in check_ids:
        if check not in levels:
            errors.append(f"{where}: no row for {check}")
            continue
        level, reason = levels[check]
        if level not in LEVELS:
            errors.append(f"{where}: {check} has level '{level}', expected one of {', '.join(LEVELS)}")
        elif level in NEEDS_REASON and not reason:
            errors.append(f"{where}: {check} is '{level}' without a reason")
    return errors


def list_errors(text: str, check_ids: list[str] | None = None) -> list[str]:
    """What is wrong with the shape of a conformance list; empty when it is well formed."""
    check_ids = check_ids if check_ids is not None else [c["id"] for c in bridle.conformance_checks()]
    ports, repeated = _sections(text)
    if not ports:
        return ["no port: the list needs one '## <port name>' section per port"]
    return repeated + [error for name, lines in ports.items() for error in _port_errors(name, lines, check_ids)]


def not_passed_report(text: str) -> str:
    """The rows that did not pass, for the release review to read: a `not passed:` heading, then one
    `<port>: <check>: <reason>` line each, or `not passed: none`. A list with such rows is still a valid list."""
    rows = not_passed_rows(text)
    if not rows:
        return "not passed: none"
    return "not passed:\n" + "\n".join(f"{port}: {check}: {reason}" for port, check, reason in rows)


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else DEFAULT_PATH
    if not path.is_file():
        print(f"conformance_list.py: {path} does not exist: the release review writes the conformance list "
              "before the release is checked", file=sys.stderr)
        return 2
    text = path.read_text(encoding="utf-8")
    print(not_passed_report(text))
    errors = release_errors(text, release_version()) + list_errors(text)
    if errors:
        print(f"conformance_list.py: {path.name} is not a complete conformance list:\n  " + "\n  ".join(errors),
              file=sys.stderr)
        return 2
    print(f"conformance list: {path.name} covers every check for every port it lists")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
