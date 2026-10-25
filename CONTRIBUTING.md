# Contributing

The specification is `README.md` (prose), `bridle.ksy` (byte layout and every code), `vectors.yaml` and
`scenarios.yaml` (examples). The Python package in `python/bridle/` is the reference codec, the session
tools and the conformance runner; the decisions behind the design are in [`docs/adr/`](docs/adr/README.md).

## Checking a change

`make check` runs everything: the Kaitai compile, `tools/check_spec.py` (the `.ksy`, vectors, scenarios,
conformance checks, schemas, codec and README tables agree), the Python tests, the wire guard (needs the release
tags: `git fetch --tags`) and `yamllint`. It needs `java` (8 or later),
Python 3.11 or later and `curl`; the pinned Kaitai compiler and a Python environment are installed under
`build/tools/` on first use.

Codes are edited only in `bridle.ksy`. After a change there or in `conformance.yaml`, `make gen` re-renders the derived files: the code tables and the conformance tables in
`README.md`, and `vectors.yaml`. The list of conformance checks is `conformance.yaml`.

`make site` renders the specification to `build/site/` (needs Graphviz).

## What needs a release

A documentation edit, a tooling change and a change to the conformance runner or the generators need nothing: commit
and push. The version rules are in the README (section 10): the **protocol version** (`major.minor`, in
`bridle.ksy`) changes with the wire or the required behaviour, the **release version** (`major.minor.patch`, in
`pyproject.toml`) is what a tag names. `make check` includes the wire guard (`tools/wire_guard.py`): within one
protocol version the generated headers, the vectors and the scenarios must equal the nearest release tag's, free text
aside. A change that makes it fail needs the next protocol minor. The guard does not read normative prose: a change to
the text of the README that changes what a co-processor must do is the next protocol minor as well, even though no
check catches it.

## Cutting a release

In this order, because a tag whose release job fails is used up (a tag never moves):

1. Set the release version in `pyproject.toml` (`major.minor.patch`); for a new protocol version also set
   `-protocol-version` in `bridle.ksy` and `protocol` in `scenarios.yaml`, then `make gen`. A new protocol version
   also ships the step that migrates session recordings into it: register it in `python/bridle/migrate.py` and name
   its origin in the `.ksy` meta (`-migration-from`), or declare there (`-migration: none` with a
   `-migration-reason`) that none is possible; `make check` fails otherwise. A linter rule added in the version
   carries its `Since` in `python/bridle/session.py`.
2. `make release`, then copy `dist/SHA256SUMS` to `release/SHA256SUMS`.
3. Commit.
4. `make check` and `make release-check`.
5. Tag the commit `bridle-v<release version>` (annotated).
6. Push the commit and the tag. The release job checks that the tag equals the release version, runs the checks,
   rebuilds the files, fails unless they match `release/SHA256SUMS`, and attaches them to the GitHub release.

The site is published from `main` by its own workflow once the repository is public and Pages is on.
