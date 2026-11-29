#!/usr/bin/env python3
"""Prove that a release which says it only renamed things changed no byte.

A protocol version whose `bridle.ksy` `meta` carries `-names-only: true` claims that it differs from the version it
migrates from (`-migration-from`) in names and descriptions only (docs/adr/0012). This guard takes the rename table
of that migration step (`python/bridle/migrate.py`, `RENAMES_<major>_<minor>`), applies it to the files of the
newest release tag of the older version, and compares the result with the working tree:

  (a) `bridle.ksy` as data, free text removed: every type, field, width, enum value and number is where it was;
  (b) `vectors.yaml`: every vector is still there under its new name, with the same decoded fields and the same
      bytes. The one byte that may differ is `proto_minor` of a `ready`, which reports the version;
  (c) `scenarios.yaml` as data, free text removed;
  (d) the ids and groups of `conformance.yaml`;
  (e) the protocol and scenarios headers a C++ consumer compiles: rendered from the older tag by that tag's own
      generators and from the working tree by this checkout's, comments removed, and compared after the table's
      renames are applied to the older header's identifiers. This is where a generator that mixed up two renamed
      constants, or the bytes of a scenario's events (which the generator completes from the scenario's fields),
      would show. The vectors header is a rendering of the `hex` that (b) compares.

Any other difference fails and names the place. Without `-names-only` there is nothing to prove and the guard passes.

Usage: names_guard.py [--repo DIR]      (default: the repository this file is in)
"""

from __future__ import annotations

import argparse
import copy
import difflib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "python"))
sys.path.insert(0, str(HERE / "tools"))

import wire_guard  # noqa: E402  (the normalisers and the git helper)
from bridle import bridle, migrate  # noqa: E402

#: `meta` keys that state the version, not the layout.
VERSION_META = ("-protocol-version", "-migration-from", "-names-only")
_TOKEN = r"(?<![A-Za-z0-9_]){}(?![A-Za-z0-9_])"


def _tokens(text, names: dict[str, str]):
    """`text` with every whole word that `names` renames replaced; anything that is not a string comes back as is."""
    if not isinstance(text, str):
        return text
    for old, new in names.items():
        text = re.sub(_TOKEN.format(re.escape(old)), new, text)
    return text


def _case_key(key: str, table: dict) -> str:
    """A switch case such as `msg_type::rx` with its enum and value renamed."""
    if "::" not in key:
        return key
    enum, value = key.split("::")
    return f"{table['enums'].get(enum, enum)}::{table['values'].get(enum, {}).get(value, value)}"


def _field(field: dict, names: dict[str, str], table: dict) -> dict:
    out = dict(field)
    out["id"] = names.get(out["id"], out["id"])
    if "enum" in out:
        out["enum"] = table["enums"].get(out["enum"], out["enum"])
    kind = out.get("type")
    if isinstance(kind, dict):
        out["type"] = {**kind, "cases": {_case_key(k, table): table["types"].get(v, v) for k, v in kind["cases"].items()}}
    elif isinstance(kind, str):
        out["type"] = table["types"].get(kind, kind)
    for key in ("if", "size", "repeat-expr"):
        if key in out:
            out[key] = _tokens(out[key], names)
    return out


def _enum_value(enum: str, value, table: dict):
    names = table["values"].get(enum, {})
    if not isinstance(value, dict):
        return names.get(value, value)
    out = {table["profile_keys"].get(k, k) if enum == "phy_profile" else k: v for k, v in value.items()}
    out["id"] = names.get(out["id"], out["id"])
    messages = table["values"].get("msg_type", {})
    if "-events" in out:  # `rx.ok`, `frame_start.sync`: a message and one of its states
        out["-events"] = [".".join([messages.get(e.split(".")[0], e.split(".")[0]), *e.split(".")[1:]]) for e in out["-events"]]
    if "-replies" in out:
        out["-replies"] = [messages.get(reply, reply) for reply in out["-replies"]]
    return out


def rename_ksy(ksy: dict, table: dict) -> dict:
    """The older `.ksy` (as data) with every name of `table` applied and nothing else touched."""
    out = copy.deepcopy(ksy)
    out["seq"] = [_field(f, {}, table) for f in ksy["seq"]]
    out["types"] = {
        table["types"].get(name, name): {**body, "seq": [_field(f, table["fields"].get(name, {}), table) for f in body["seq"]]}
        for name, body in ksy["types"].items()}
    out["enums"] = {table["enums"].get(enum, enum): {code: _enum_value(enum, value, table) for code, value in values.items()}
                    for enum, values in ksy["enums"].items()}
    return out


def _layout(ksy: dict) -> dict:
    """A `.ksy` as the layout it states: free text and the version keys removed."""
    data = wire_guard.strip_keys(ksy, wire_guard.KSY_FREE_TEXT)
    data["meta"] = {k: v for k, v in data.get("meta", {}).items()
                    if k not in wire_guard.KSY_META_FREE and k not in VERSION_META}
    data["enums"] = wire_guard.short_enum_entries(data.get("enums", {}))
    return data


def ksy_differences(old: dict, new: dict, table: dict) -> list[str]:
    a, b = _layout(rename_ksy(old, table)), _layout(new)
    out = []
    for section in sorted(a.keys() | b.keys()):
        if a.get(section) == b.get(section):
            continue
        if isinstance(a.get(section), dict) and isinstance(b.get(section), dict):
            out += [f"bridle.ksy: `{section}.{name}` differs in more than its names"
                    for name in sorted(a[section].keys() | b[section].keys(), key=str)
                    if a[section].get(name) != b[section].get(name)]
        else:
            out.append(f"bridle.ksy: `{section}` differs in more than its names")
    return out


def _rename_message(item: dict, rename) -> dict:
    """A mapping that carries `msg_type` (a vector, a scenario's host or expected message) under its new names."""
    out = dict(item)
    if isinstance(out.get("msg_type"), str):
        out["msg_type"], fields = rename(out["msg_type"], out.get("fields", {}))
        if "fields" in out:
            out["fields"] = fields
    return out


def vector_differences(old: dict, new: dict, table: dict, rename, minor: int) -> list[str]:
    current = {v["name"]: v for v in new["vectors"]}
    out, seen = [], set()
    for vector in old["vectors"]:
        name = table["vectors"].get(vector["name"], vector["name"])
        seen.add(name)
        if name not in current:
            out.append(f"vectors.yaml: {vector['name']} has no counterpart {name}")
            continue
        was = {**_rename_message(vector, rename), "name": name}
        if was.get("msg_type") == "ready":  # the one byte a new version changes: the version `ready` reports
            carrier = {"hex": was["decoded_hex"], "fields": dict(was["fields"])}
            migrate.set_ready_minor(carrier, minor)
            was["fields"], was["decoded_hex"] = carrier["fields"], carrier["hex"]
            was["wire_hex"] = (bridle.cobs_encode(bytes.fromhex(carrier["hex"])) + b"\x00").hex()
        if not was.get("valid", True):
            was, now = {**was, "reject_reason": ""}, {**current[name], "reject_reason": ""}
        else:
            now = current[name]
        if was != now:
            keys = sorted(k for k in was.keys() | now.keys() if was.get(k) != now.get(k))
            out.append(f"vectors.yaml: {name} differs in more than its names ({', '.join(keys)})")
    out += [f"vectors.yaml: {name} is new" for name in current if name not in seen]
    return out


def _rename_tree(node, rename):
    """Every message inside a scenario, at any depth, under its new names."""
    if isinstance(node, dict):
        node = _rename_message(node, rename) if "msg_type" in node else node
        return {k: (v if k == "fields" else _rename_tree(v, rename)) for k, v in node.items()}
    if isinstance(node, list):
        return [_rename_tree(item, rename) for item in node]
    return node


def scenario_differences(old: dict, new: dict, table: dict, rename) -> list[str]:
    current = {s["name"]: s for s in wire_guard.normalize_scenarios(new)["scenarios"]}
    out, seen = [], set()
    for scenario in wire_guard.normalize_scenarios(old)["scenarios"]:
        name = table["scenarios"].get(scenario["name"], scenario["name"])
        seen.add(name)
        was = {**_rename_tree(scenario, rename), "name": name,
               "covers": [table["checks"].get(check, check) for check in scenario.get("covers", [])]}
        if name not in current:
            out.append(f"scenarios.yaml: {scenario['name']} has no counterpart {name}")
        elif was != current[name]:
            out.append(f"scenarios.yaml: {name} differs in more than its names")
    out += [f"scenarios.yaml: {name} is new" for name in current if name not in seen]
    return out


def check_differences(old: dict, new: dict, table: dict) -> list[str]:
    def listing(data, names):
        return [(names.get(c["id"], c["id"]), c["group"], c.get("independent_confirmation")) for c in data["checks"]]
    was, now = listing(old, table["checks"]), listing(new, {})
    return [] if sorted(was) == sorted(now) else ["conformance.yaml: the checks differ in more than their ids"]


#: Renders the generated headers a guard compares, with whichever generators PYTHONPATH names; the protocol header's
#: generator had another name before 0.9.
_RENDER = """
import json
from bridle import cpp_gen
from bridle._data import data_path
protocol = getattr(cpp_gen, "protocol_header", None) or cpp_gen.enums_header
print(json.dumps({"generators": cpp_gen.__file__, "protocol": protocol(),
                  "scenarios": cpp_gen.scenarios_header(data_path("scenarios.yaml"))}))
"""
#: The inputs of the older tag that its generators need.
_TAG_FILES = ("python", *wire_guard.INPUTS)


def _camel(name: str) -> str:
    return "".join(part.capitalize() for part in name.split("_"))


def header_renames(table: dict) -> dict[str, str]:
    """The table as the generated headers spell it: enum values, fields and constants in upper case, enums in camel
    case, the fixed body size of a renamed message, scenario names as string literals. Two renames of one old
    spelling to different new ones would make the comparison meaningless, so they are refused."""
    out: dict[str, str] = {}

    def add(old: str, new: str) -> None:
        if out.setdefault(old, new) != new:
            raise ValueError(f"the rename table maps {old} to both {out[old]} and {new}")

    for names in [*table["values"].values(), *table["fields"].values()]:
        for old, new in names.items():
            add(old.upper(), new.upper())
    for old, new in table["types"].items():
        add(f"{old.upper()}_BODY_FIXED_BYTES", f"{new.upper()}_BODY_FIXED_BYTES")
    for old, new in table["enums"].items():
        add(_camel(old), _camel(new))
    for old, new in table["constants"].items():
        add(old, new)
    for old, new in table["scenarios"].items():
        add(f'"{old}"', f'"{new}"')
    return out


def _renamed_line(line: str, renames: dict[str, str]) -> str:
    """`line` with every identifier and string literal that `renames` names replaced, in one pass (no chains)."""
    return re.sub(r'"[^"]*"|[A-Za-z_][A-Za-z0-9_]*', lambda m: renames.get(m.group(0), m.group(0)), line)


def header_differences(old: dict[str, list[str]], new: dict[str, list[str]], table: dict, origin_minor: int,
                       minor: int) -> list[str]:
    """What differs between the older release's headers (`old`, comment-free lines by header) and the tree's beyond
    the renames of `table` and the protocol minor the protocol header states."""
    renames = header_renames(table)
    out = []
    for name in sorted(old.keys() | new.keys()):
        was = [_renamed_line(line, renames) for line in old.get(name, [])]
        was = [line.replace(f"PROTO_MINOR = {origin_minor};", f"PROTO_MINOR = {minor};") for line in was]
        now = new.get(name, [])
        if was != now:
            diff = [line for line in difflib.unified_diff(was, now, "older", "tree", n=0, lineterm="")
                    if not line.startswith(("---", "+++", "@@"))]
            out.append(f"bridle_{name}.h differs in more than its names ({len(diff)} lines), first: " + "; ".join(diff[:4]))
    return out


def render_headers(python_dir: Path, data_dir: Path) -> dict[str, list[str]] | str:
    """The protocol and scenarios headers (comments removed) that the generators in `python_dir` render from the
    inputs in `data_dir`, or the error text when they cannot.

    `python -c` puts its working directory first on the import path, ahead of PYTHONPATH, so the child runs in
    `python_dir`; and it reports which generators it imported, so a `bridle` found anywhere else is an error rather
    than a comparison of the tree with itself."""
    env = {**os.environ, "BRIDLE_DATA_DIR": str(data_dir), "PYTHONPATH": str(python_dir)}
    result = subprocess.run([sys.executable, "-c", _RENDER], capture_output=True, text=True, env=env, cwd=python_dir)
    if result.returncode:
        return result.stderr.strip().splitlines()[-1] if result.stderr.strip() else f"exit {result.returncode}"
    rendered = json.loads(result.stdout)
    generators = Path(rendered.pop("generators")).resolve()
    if not generators.is_relative_to(python_dir.resolve()):
        return f"the generators came from {generators}, not from {python_dir}"
    return {name: wire_guard.strip_comments(text) for name, text in rendered.items()}


def tag_headers(repo: Path, tag: str) -> dict[str, list[str]] | str:
    """The headers of release `tag` as its own generators render them from its own inputs."""
    archive = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", tag, *_TAG_FILES], capture_output=True)
    if archive.returncode:
        return archive.stderr.decode(errors="replace").strip() or f"git archive exit {archive.returncode}"
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(tmp, filter="data")
        return render_headers(Path(tmp) / "python", Path(tmp))


def check(repo: Path) -> int:
    tree = {name: yaml.safe_load((repo / name).read_text(encoding="utf-8"))
            for name in (*wire_guard.INPUTS, "conformance.yaml")}
    meta = tree["bridle.ksy"]["meta"]
    version = str(meta["-protocol-version"])
    if not meta.get("-names-only"):
        print(f"names-guard: protocol {version} does not claim to be names only, nothing to prove (skipped)")
        return 0
    origin = str(meta.get("-migration-from", ""))
    table = getattr(migrate, f"RENAMES_{version.replace('.', '_')}", None)
    rename = getattr(migrate, f"rename_message_{version.replace('.', '_')}", None)
    if table is None or rename is None or (origin, version) not in migrate.STEPS:
        print(f"names-guard: protocol {version} is names only but migrate.py has no rename table for {origin} -> {version}")
        return 1
    tags = wire_guard.git(repo, "tag", "--list", f"bridle-v{origin}.*", "--sort=-v:refname").stdout.split()
    if not tags:
        print(f"names-guard: no release tag of protocol {origin} to compare with: run `git fetch --tags`")
        return 1
    older = {}
    for name in tree:
        shown = wire_guard.git(repo, "show", f"{tags[0]}:{name}")
        if shown.returncode:
            print(f"names-guard: {tags[0]} has no {name}: cannot compare")
            return 1
        older[name] = yaml.safe_load(shown.stdout)
    headers_old, headers_new = tag_headers(repo, tags[0]), render_headers(repo / "python", repo)
    for side, headers in ((tags[0], headers_old), ("the working tree", headers_new)):
        if isinstance(headers, str):
            print(f"names-guard: the headers of {side} cannot be rendered: {headers}")
            return 1
    minor = int(version.split(".")[1])
    problems = (ksy_differences(older["bridle.ksy"], tree["bridle.ksy"], table)
                + vector_differences(older["vectors.yaml"], tree["vectors.yaml"], table, rename, minor)
                + scenario_differences(older["scenarios.yaml"], tree["scenarios.yaml"], table, rename)
                + check_differences(older["conformance.yaml"], tree["conformance.yaml"], table)
                + header_differences(headers_old, headers_new, table, int(origin.split(".")[1]), minor))
    if problems:
        print(f"names-guard: protocol {version} says it only renamed things, but against {tags[0]}:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print(f"names-guard: OK (protocol {version} equals {tags[0]} in every byte; only names differ)")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", type=Path, default=HERE)
    return check(parser.parse_args(argv[1:]).repo.resolve())


if __name__ == "__main__":
    sys.exit(main(sys.argv))
