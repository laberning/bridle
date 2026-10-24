#!/usr/bin/env python3
"""Render one layout diagram per Bridle message from the .ksy, for the docs site.

The Kaitai compiler's `graphviz` target draws the whole format as one graph: one cluster per type,
edges from a field to the type it uses. That picture is too large to read (about 2600 x 3300 pt), so
this tool cuts it per message: for every message type in the root `body` switch it keeps the body's
cluster plus every cluster reachable from it (e.g. `tx` -> `strobe`), and renders that with `dot`.

Usage:
    ksy_diagrams.py OUTDIR [--ksy KSY] [--format svg|png]

Writes OUTDIR/<msg_type>.<fmt> for every message with a body (messages without one, such as
`hello`, get no diagram) and OUTDIR/overview.<fmt> for the whole graph. The compiler is the pinned
one of tools/spec-tools.sh (Java); `dot` comes from Graphviz. Exits non-zero if either fails, or
if a message's body type has no cluster in the graph. docs/build_site.py runs it and links the
diagrams from the site.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_KSY = REPO_ROOT / "bridle.ksy"
KSC = [str(REPO_ROOT / "tools" / "spec-tools.sh"), "ksc"]
CLUSTER = re.compile(r"subgraph cluster__(\w+) \{")


def body_types(ksy: Path) -> dict[str, str]:
    """{message: body type} for every message with a body, in .ksy order."""
    import yaml  # only the diagram build needs PyYAML

    body = next(f for f in yaml.safe_load(ksy.read_text())["seq"] if f["id"] == "body")
    return {case.split("::")[1]: type_name for case, type_name in body["type"]["cases"].items()}


def clusters_of(dot: str) -> dict[str, str]:
    """Every `subgraph cluster__<type> { ... }` block (types nest inside the root cluster), by brace matching."""
    out = {}
    for m in CLUSTER.finditer(dot):
        depth, j = 0, m.end() - 1
        while True:
            if dot[j] == "{":
                depth += 1
            elif dot[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        out[m.group(1)] = dot[m.start():j + 1]
    return out


def edge_ends(line: str) -> tuple[str, str]:
    a, b = line.split("[")[0].split("->")
    return a.strip().split(":")[0], b.strip().split(":")[0]


def same_table(line: str) -> bool:
    """True for an edge between two cells of the same table (one Graphviz node)."""
    a, b = edge_ends(line)
    return a == b


def render_all(ksy: Path, outdir: Path, fmt: str) -> int:
    outdir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(KSC + ["-t", "graphviz", "--outdir", tmp, str(ksy)], check=True, capture_output=True)
        dot = next(Path(tmp).glob("*.dot")).read_text()
    clusters = clusters_of(dot)
    edges = [line for line in dot.splitlines() if "->" in line]
    by_len = sorted(clusters, key=len, reverse=True)

    def owner(node: str) -> str | None:
        return next((name for name in by_len if node.startswith(name + "__")), None)

    def reachable(root: str) -> set[str]:
        seen, todo = {root}, [root]
        while todo:
            current = todo.pop()
            for line in edges:
                a, b = (owner(n) for n in edge_ends(line))
                if a == current and b and b not in seen:
                    seen.add(b)
                    todo.append(b)
        return seen

    def render(text: str, name: str) -> None:
        subprocess.run(["dot", f"-T{fmt}", "-o", str(outdir / f"{name}.{fmt}")], input=text.encode(), check=True)

    errors = 0
    for msg, type_name in body_types(ksy).items():
        if type_name not in clusters:
            print(f"{msg}: body type {type_name} has no cluster in the graph")
            errors += 1
            continue
        keep = reachable(type_name)
        # A dependency edge inside one table (`len_payload` -> `payload`'s size, a flag -> its
        # `if` row, `id` -> `switch (id)`) can only be drawn as a loop through the table's own
        # rows, and the table already prints that dependency in the cell it controls.
        kept_edges = [line for line in edges
                      if all(owner(n) in keep for n in edge_ends(line)) and not same_table(line)]
        render("digraph {\n\trankdir=LR;\n\tnode [shape=plaintext];\n"
               + "\n".join(clusters[k] for k in sorted(keep)) + "\n" + "\n".join(kept_edges) + "\n}\n", msg)
    render(dot, "overview")
    return 1 if errors else 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("outdir", type=Path)
    parser.add_argument("--ksy", type=Path, default=DEFAULT_KSY)
    parser.add_argument("--format", default="svg", choices=["svg", "png"])
    args = parser.parse_args(argv[1:])
    return render_all(args.ksy, args.outdir, args.format)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
