#!/usr/bin/env python3
"""Fail when the wire or the required behaviour changed without a new protocol version.

The release version is major.minor.patch; the protocol version is its major.minor (SPECIFICATION.md section 10.5). A
patch release carries tooling, conformance-runner, generator and editorial changes only. This guard compares the
working tree with the nearest release tag (`git describe --tags --abbrev=0 --match 'bridle-v*'`):

- no tag: nothing to compare, a notice is printed and the guard passes;
- the `-protocol-version` of the tag's bridle.ksy differs from the tree's: the protocol was bumped, pass;
- otherwise the tag's and the tree's inputs are compared, both through the generators of this checkout:
  (a) the three C++ headers (protocol, vectors, scenarios) rendered from each side's inputs, comments stripped;
  (b) vectors.yaml and scenarios.yaml as data, free text removed (`reject_reason` of an invalid vector and the
      `description` of a scenario);
  (c) bridle.ksy as data, `doc` and `doc-ref` removed at any depth and the descriptive `meta` keys (`title`,
      `license`, `ks-version`) removed: the headers do not show every wire detail (a field's width or
      signedness, the fixed bytes of a message);
  (d) the ids and groups of conformance.yaml, when the tag has one: a check added or removed changes what a
      co-processor must pass.
  Any difference fails and names what changed. The working tree is compared, not HEAD, so that `make check`
  catches the change before it is committed; in CI they are the same.

It does not see normative prose: a change to the text of SPECIFICATION.md that changes what a co-processor must do is the
next protocol minor all the same (CONTRIBUTING.md).

Usage: wire_guard.py [--repo DIR]      (default: the repository this file is in)
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent.parent
INPUTS = ("bridle.ksy", "vectors.yaml", "scenarios.yaml")
#: Free text of the .ksy: ignored by every implementation, so a change to it is not a wire change.
KSY_FREE_TEXT = ("doc", "doc-ref")
#: `meta` keys that describe the file or the compiler it is written for, not the wire.
KSY_META_FREE = ("title", "license", "ks-version")
TAG_PATTERN = "bridle-v*"

_RENDER = """
import json, sys
from pathlib import Path
from bridle import cpp_gen
from bridle._data import data_path
print(json.dumps({
    "protocol": cpp_gen.protocol_header(),
    "vectors": cpp_gen.vectors_header(data_path("vectors.yaml")),
    "scenarios": cpp_gen.scenarios_header(data_path("scenarios.yaml")),
}))
"""


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def normalize_vectors(data: dict) -> dict:
    """vectors.yaml without its free text: the `reject_reason` of an invalid vector is blanked (the schema requires it)."""
    out = dict(data)
    out["vectors"] = [{**v, "reject_reason": ""} if not v.get("valid", True) else dict(v) for v in data["vectors"]]
    return out


def normalize_scenarios(data: dict) -> dict:
    """scenarios.yaml without its free text: the `description` of each scenario."""
    out = dict(data)
    out["scenarios"] = [{k: v for k, v in s.items() if k != "description"} for s in data["scenarios"]]
    return out


def normalize_ksy(text: str) -> dict:
    """bridle.ksy as data without its free text: `doc`/`doc-ref` at any depth, the descriptive `meta` keys."""
    data = strip_keys(yaml.safe_load(text), KSY_FREE_TEXT)
    data["meta"] = {k: v for k, v in data.get("meta", {}).items() if k not in KSY_META_FREE}
    data["enums"] = short_enum_entries(data.get("enums", {}))
    return data


def short_enum_entries(enums: dict) -> dict:
    """`enums` (free text already stripped) with every entry in the form short_enum_entry() gives it."""
    return {name: {value: short_enum_entry(entry) for value, entry in entries.items()} for name, entries in enums.items()}


def short_enum_entry(entry):
    """An enum entry in its short form where it says no more than its name: `0: {id: none}` (what is left of an
    entry once its `doc` is stripped) and `0: none` are two spellings of one entry, so giving a value a description
    is not a wire change. An entry with any other key keeps its long form."""
    if isinstance(entry, dict) and set(entry) == {"id"}:
        return entry["id"]
    return entry


def strip_keys(node, keys: tuple[str, ...]):
    """`node` without the mapping keys `keys`, at any depth."""
    if isinstance(node, dict):
        return {k: strip_keys(v, keys) for k, v in node.items() if k not in keys}
    if isinstance(node, list):
        return [strip_keys(item, keys) for item in node]
    return node


def strip_comments(header: str) -> list[str]:
    """The header's code: comment-only lines dropped, trailing `//`/`///<` comments cut."""
    lines = []
    for line in header.splitlines():
        code = re.sub(r"\s*//.*$", "", line).rstrip()
        if code.strip():
            lines.append(code)
    return lines


def render(inputs: dict[str, str]) -> dict[str, list[str]] | str:
    """The three headers (comments stripped) the generators of this checkout render from `inputs`
    (file name -> text), or the error text when they cannot read them."""
    with tempfile.TemporaryDirectory() as tmp:
        for name, text in inputs.items():
            data = text
            if name == "vectors.yaml":
                data = yaml.safe_dump(normalize_vectors(yaml.safe_load(text)), sort_keys=False, width=100000)
            elif name == "scenarios.yaml":
                data = yaml.safe_dump(normalize_scenarios(yaml.safe_load(text)), sort_keys=False, width=100000)
            (Path(tmp) / name).write_text(data, encoding="utf-8")
        env = {**os.environ, "BRIDLE_DATA_DIR": tmp, "PYTHONPATH": str(HERE / "python")}
        result = subprocess.run([sys.executable, "-c", _RENDER], capture_output=True, text=True, env=env)
        if result.returncode:
            return result.stderr.strip().splitlines()[-1] if result.stderr.strip() else f"exit {result.returncode}"
        return {name: strip_comments(text) for name, text in json.loads(result.stdout).items()}


def data_differences(old: dict[str, str], new: dict[str, str]) -> list[str]:
    """What differs, free text aside: vectors and scenarios by name, the .ksy as a whole, the conformance check list."""
    out = []
    for filename, key, normalize in (("vectors.yaml", "vectors", normalize_vectors),
                                     ("scenarios.yaml", "scenarios", normalize_scenarios)):
        a = {item["name"]: item for item in normalize(yaml.safe_load(old[filename]))[key]}
        b = {item["name"]: item for item in normalize(yaml.safe_load(new[filename]))[key]}
        for name in sorted(a.keys() | b.keys()):
            if name not in b:
                out.append(f"{filename}: {name} was removed")
            elif name not in a:
                out.append(f"{filename}: {name} was added")
            elif a[name] != b[name]:
                out.append(f"{filename}: {name} changed")
    ksy_old, ksy_new = (normalize_ksy(side["bridle.ksy"]) for side in (old, new))
    for key in sorted(ksy_old.keys() | ksy_new.keys()):
        a, b = ksy_old.get(key), ksy_new.get(key)
        if a == b:
            continue
        if isinstance(a, dict) and isinstance(b, dict):
            # Name the message, type or enum that changed, not only the section.
            for sub in sorted(a.keys() | b.keys(), key=str):
                if a.get(sub) != b.get(sub):
                    out.append(f"bridle.ksy: `{key}.{sub}` changed")
        else:
            out.append(f"bridle.ksy: `{key}` changed")
    if "conformance.yaml" in old and "conformance.yaml" in new:
        def listing(text):
            return [(c["id"], c["group"]) for c in yaml.safe_load(text)["checks"]]
        if listing(old["conformance.yaml"]) != listing(new["conformance.yaml"]):
            out.append("conformance.yaml: the list of checks changed")
    return out


def protocol_version(ksy_text: str) -> str:
    return str(yaml.safe_load(ksy_text)["meta"]["-protocol-version"])


def check(repo: Path) -> int:
    inside = git(repo, "rev-parse", "--is-inside-work-tree")
    if inside.returncode or inside.stdout.strip() != "true":
        print(f"wire-guard: {repo} is not a git repository: there is no release tag to compare with")
        return 1
    if git(repo, "rev-parse", "--is-shallow-repository").stdout.strip() == "true":
        print("wire-guard: this is a shallow clone, which may hide the release tags: run `git fetch --unshallow --tags`")
        return 1
    tag = git(repo, "describe", "--tags", "--abbrev=0", "--match", TAG_PATTERN)
    if tag.returncode:
        if git(repo, "tag", "--list", TAG_PATTERN).stdout.strip():
            print("wire-guard: release tags exist but none is reachable from HEAD; compare with one of them by hand")
            return 1
        print("wire-guard: no release tag yet, nothing to compare (skipped)")
        return 0
    tag = tag.stdout.strip()
    old = {}
    for name in INPUTS:
        shown = git(repo, "show", f"{tag}:{name}")
        if shown.returncode:
            print(f"wire-guard: {tag} has no {name}: cannot compare")
            return 1
        old[name] = shown.stdout
    new = {name: (repo / name).read_text(encoding="utf-8") for name in INPUTS}
    shown = git(repo, "show", f"{tag}:conformance.yaml")
    if shown.returncode == 0 and (repo / "conformance.yaml").is_file():
        old["conformance.yaml"], new["conformance.yaml"] = shown.stdout, (repo / "conformance.yaml").read_text(encoding="utf-8")
    if protocol_version(old["bridle.ksy"]) != protocol_version(new["bridle.ksy"]):
        print(f"wire-guard: protocol {protocol_version(old['bridle.ksy'])} ({tag}) -> "
              f"{protocol_version(new['bridle.ksy'])}: bumped, nothing to guard")
        return 0

    problems: list[str] = []
    rendered_old, rendered_new = render(old), render(new)
    if isinstance(rendered_old, str):
        print(f"wire-guard: the generators of this checkout cannot read the inputs of {tag}: {rendered_old}")
        return 1
    if isinstance(rendered_new, str):
        print(f"wire-guard: the generators cannot read the inputs of the working tree: {rendered_new}")
        return 1
    for name in ("protocol", "vectors", "scenarios"):
        if rendered_old[name] != rendered_new[name]:
            diff = [line for line in difflib.unified_diff(rendered_old[name], rendered_new[name], f"{tag}", "tree", n=0,
                                                          lineterm="") if not line.startswith(("---", "+++", "@@"))]
            problems.append(f"bridle_{name}.h differs from {tag} ({len(diff)} changed lines), first: "
                            + "; ".join(diff[:4]))
    problems += [f"{item} (since {tag})" for item in data_differences(old, new)]
    if problems:
        print(f"wire-guard: the wire or the required behaviour changed since {tag} within protocol "
              f"{protocol_version(new['bridle.ksy'])}:")
        for problem in problems:
            print(f"  - {problem}")
        print("A change like this needs the next protocol minor (-protocol-version in bridle.ksy); "
              "a patch release carries tooling and editorial changes only.")
        return 1
    print(f"wire-guard: OK (the wire and the required behaviour equal {tag})")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", type=Path, default=HERE)
    return check(parser.parse_args(argv[1:]).repo.resolve())


if __name__ == "__main__":
    sys.exit(main(sys.argv))
