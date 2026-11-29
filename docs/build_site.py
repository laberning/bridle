#!/usr/bin/env python3
"""Render the specification, its ADRs and the per-message diagrams to a static site.

Usage: build_site.py OUTDIR

OUTDIR gets index.html (README.md, the first page), specification.html (SPECIFICATION.md, the specification),
adr/<name>.html for every ADR in docs/adr/,
diagrams.html with the per-message layout diagrams (docs/ksy_diagrams.py, needs Graphviz and the
pinned Kaitai compiler), and the data files the specification links to (bridle.ksy, vectors.yaml,
scenarios.yaml, conformance.yaml, the schemas). Markdown links between pages are rewritten to the pages' HTML names;
mermaid fences become diagrams drawn in the browser.
"""

from __future__ import annotations

import html
import re
import shutil
import subprocess
import sys
from pathlib import Path

import markdown

ROOT = Path(__file__).resolve().parent.parent
MERMAID = "https://cdn.jsdelivr.net/npm/mermaid@11.4.0/dist/mermaid.min.js"
DATA_FILES = ["bridle.ksy", "vectors.yaml", "scenarios.yaml", "conformance.yaml", "vectors.schema.yaml",
              "scenarios.schema.yaml", "conformance.schema.yaml", "session.schema.yaml"]
STYLE = """
body { font: 16px/1.55 system-ui, sans-serif; margin: 0; color: #1f2328; background: #fff; }
nav { background: #f6f8fa; border-bottom: 1px solid #d0d7de; padding: .6rem 1rem; }
nav a { margin-right: 1.2rem; text-decoration: none; color: #0969da; }
main { max-width: 56rem; margin: 0 auto; padding: 1rem; }
table { border-collapse: collapse; display: block; overflow-x: auto; }
th, td { border: 1px solid #d0d7de; padding: .25rem .6rem; }
code, pre { font: 14px ui-monospace, monospace; background: #f6f8fa; }
pre { padding: .7rem; overflow-x: auto; }
@media (prefers-color-scheme: dark) {
  body { color: #e6edf3; background: #0d1117; }
  nav, code, pre { background: #161b22; }
  nav { border-color: #30363d; }
  th, td { border-color: #30363d; }
  a, nav a { color: #58a6ff; }
}
"""
# The Markdown pages of the repository root and the page each becomes.
PAGES = {"README.md": "index.html", "SPECIFICATION.md": "specification.html"}
NAV = '<nav><a href="{root}index.html">Bridle</a><a href="{root}specification.html">Specification</a>' \
      '<a href="{root}diagrams.html">Message diagrams</a><a href="{root}adr/index.html">Architecture Decision Records</a>' \
      '<a href="https://github.com/laberning/bridle">Source</a></nav>'


def render(text: str) -> str:
    body = markdown.markdown(text, extensions=["tables", "fenced_code", "toc"])
    return re.sub(r'<pre><code class="language-mermaid">(.*?)</code></pre>',
                  lambda m: f'<pre class="mermaid">{m.group(1)}</pre>', body, flags=re.S)


def rewrite_links(body: str, adr: bool) -> str:
    """`foo.md` -> `foo.html`, the root pages to their names in PAGES; from a root page `docs/adr/` -> `adr/` and the
    ADR overview `docs/adr/README.md` -> `adr/index.html`; from an ADR `../../x` -> `../x`."""
    def fix(m: re.Match) -> str:
        target = m.group(1)
        if re.match(r"[a-z]+:", target) or target.startswith("#"):
            return m.group(0)
        if adr:
            target = target.replace("../../", "../")
        else:
            target = target.replace("docs/adr/", "adr/")
            target = re.sub(r"^adr/README\.md(?=#|$)", "adr/index.html", target)
        target = re.sub(r"^((?:\.\./)*)(README\.md|SPECIFICATION\.md)(?=#|$)", lambda p: p[1] + PAGES[p[2]], target)
        target = re.sub(r"\.md(#|$)", r".html\1", target)
        return f'href="{target}"'
    return re.sub(r'href="([^"]+)"', fix, body)


def page(title: str, body: str, root: str) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)}</title>'
            f"<style>{STYLE}</style></head><body>{NAV.format(root=root)}<main>{body}</main>"
            f'<script type="module">import mermaid from "{MERMAID}"; mermaid.initialize({{startOnLoad: true}});</script>'
            "</body></html>\n")


def title_of(text: str, fallback: str) -> str:
    return next((line[2:].strip() for line in text.splitlines() if line.startswith("# ")), fallback)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    out = Path(argv[1])
    shutil.rmtree(out, ignore_errors=True)
    (out / "adr").mkdir(parents=True)
    for name in DATA_FILES:
        shutil.copy(ROOT / name, out / name)

    for source, name in PAGES.items():
        text = (ROOT / source).read_text()
        (out / name).write_text(page(title_of(text, "Bridle"), rewrite_links(render(text), adr=False), ""))

    entries = []
    for path in sorted((ROOT / "docs" / "adr").glob("[0-9]*.md")):
        text = path.read_text()
        title = title_of(text, path.stem)
        entries.append((path.stem + ".html", title))
        (out / "adr" / f"{path.stem}.html").write_text(page(title, rewrite_links(render(text), adr=True), "../"))
    listing = "<h1>Architecture Decision Records</h1><ul>" + "".join(f'<li><a href="{n}">{html.escape(t)}</a></li>' for n, t in entries) + "</ul>"
    (out / "adr" / "index.html").write_text(page("Architecture Decision Records", listing, "../"))

    subprocess.run([sys.executable, str(ROOT / "docs" / "ksy_diagrams.py"), str(out / "diagrams")], check=True)
    svgs = sorted(p.stem for p in (out / "diagrams").glob("*.svg") if p.stem != "overview")
    items = "".join(f'<li><a href="diagrams/{n}.svg">{n}</a></li>' for n in svgs)
    diagrams = ("<h1>Message diagrams</h1><p>One layout diagram per message, drawn from "
                '<a href="bridle.ksy"><code>bridle.ksy</code></a> by the Kaitai Struct compiler; all messages '
                f'together: <a href="diagrams/overview.svg">overview</a>.</p><ul>{items}</ul>')
    (out / "diagrams.html").write_text(page("Message diagrams", diagrams, ""))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
