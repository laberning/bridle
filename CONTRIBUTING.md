# Contributing

The specification is `SPECIFICATION.md` (prose), `bridle.ksy` (byte layout and every code), `vectors.yaml` and
`scenarios.yaml` (examples). `README.md` is the first page and holds no normative text. The Python package in `python/bridle/` is the reference codec, the session
tools and the conformance runner; the decisions behind the design are in the [Architecture Decision Records](docs/adr/README.md).

## Checking a change

`make check` runs everything: the Kaitai compile and a compile of the C++ parser it gives (needs `g++`), `tools/check_spec.py` (the `.ksy`, vectors, scenarios,
conformance checks, schemas, codec and specification tables agree), the Python tests, the wire guard and the names guard (both need the release
tags: `git fetch --tags`) and `yamllint`. It needs `java` (8 or later),
Python 3.11 or later and `curl`; the pinned Kaitai compiler and a Python environment are installed under
`build/tools/` on first use.

Codes are edited only in `bridle.ksy`. After a change there or in `conformance.yaml`, `make gen` re-renders the derived files: the code tables and the conformance tables in
`SPECIFICATION.md`, and `vectors.yaml`. The list of conformance checks is `conformance.yaml`.

`make site` renders the specification to `build/site/` (needs Graphviz).

## What needs a release

A documentation edit, a tooling change and a change to the conformance runner or the generators need nothing: commit
and push. The version rules are in the specification (section 10): the **protocol version** (`major.minor`, in
`bridle.ksy`) changes with the wire or the required behaviour, the **release version** (`major.minor.patch`, in
`pyproject.toml`) is what a tag names. `make check` includes the wire guard (`tools/wire_guard.py`): within one
protocol version the generated headers, the vectors and the scenarios must equal the nearest release tag's, free text
aside. A change that makes it fail needs the next protocol minor. The guard does not read normative prose: a change to
the text of the specification that changes what a co-processor must do is the next protocol minor as well, even though no
check catches it.

A protocol version that only renames things or corrects descriptions says so in the `.ksy` meta (`-names-only: true`)
and carries its rename table next to its migration step (`RENAMES_<major>_<minor>` and `rename_message_<major>_<minor>`
in `python/bridle/migrate.py`). The names guard (`tools/names_guard.py`) then proves in `make check` that the release
before it and the tree differ in nothing but those names, and its conformance list may repeat the earlier runs
(ADR 0012). The next protocol version removes the key. New names follow ADR 0015.

## Cutting a release

In this order, because a tag whose release job fails is used up (a tag never moves):

1. Set the release version in `pyproject.toml` (`major.minor.patch`); for a new protocol version also set
   `-protocol-version` in `bridle.ksy` and `protocol` in `scenarios.yaml`, then `make gen`. A new protocol version
   also ships the step that migrates session recordings into it: register it in `python/bridle/migrate.py` and name
   its origin in the `.ksy` meta (`-migration-from`), or declare there (`-migration: none` with a
   `-migration-reason`) that none is possible; `make check` fails otherwise. A linter rule added in the version
   carries its `Since` in `python/bridle/session.py`.
2. `make release`, then copy `dist/SHA256SUMS` to `release/SHA256SUMS`.
3. Write `release/NOTES.md`, whose first line is `# Bridle <release version>`: what changed, for a reader who
   has the release before it. It becomes the text of the GitHub release.
4. Write `release/CONFORMANCE.md` from the conformance runs of the ports the release rests on (format below). It is
   not one of the checksummed files, so a later correction to it needs no new sums. Its `Release:` line names this
   release. Commit.
5. `make check` and `make release-check`. The release check also verifies the shape of the conformance list. It
   refuses a missing file and a `Release:` line that is missing, malformed, repeated or not the version in
   `pyproject.toml`, and prints every `not passed` row (`<port>: <check>: <reason>`) for the review to weigh, the
   `not applicable` rows apart from them, and every `hardware` or `simulator` row whose Runs show failed runs
   (`passed with failed runs:`); it cannot judge whether a pass is true, so the review of the release does that.
6. Tag the commit `bridle-v<release version>` (annotated).
7. Push the commit and the tag. The release job checks that the tag equals the release version, runs the checks,
   rebuilds the files, fails unless they match `release/SHA256SUMS`, and attaches them to the GitHub release.

The conformance list names the release it belongs to once, at the top, then has one section per port, named by its
public name:

```markdown
Release: <major.minor.patch, the project version in pyproject.toml>

## <port name>

Version: <exact version or commit the runs used>
Date: <YYYY-MM-DD of the runs>
Setup: <optional: the reference radio and hooks, e.g. "reference radio: a second co-processor of the same port",
"external transmitter (--ref-cmd)", "external watcher (--watch-cmd)">

| Check | Level | Reason | Runs |
|---|---|---|---|
| C1 | hardware | | |
| Q4 | hardware | <what explains the failed runs> | 9/14 |
| F10 | simulator | <why it cannot run on hardware, or not on the bench of the release> | |
| F8 | not passed | <why> | |
| C10 | not applicable | <the capability the port lacks, e.g. "the port has one radio"> | |
```

Every check of `conformance.yaml` has one row per port. The level is `hardware`, `simulator`, `not passed` or
`not applicable`; the last three need a reason (ADR 0012, ADR 0013). `not applicable` is for a check that needs a
capability the port lacks, and its reason names it: the radio of the check's profile (`802.15.4 radio`,
`gfsk_raw radio`), a capability in the check's name (`cca`, `usb_cdc`), or `one radio` for a check that needs two. C10
also does not apply to a port with `concurrent_radios`, and a reason that names it is accepted. Runs is optional: for a
check run more than once it gives the runs that passed and the runs made (`9/14`), and the reason says what explains
the failed ones; a row run once leaves it empty. A `hardware` row needs at least one passed run (ADR 0014). The file
names nothing about the bench beyond the setup line.

The site is published from `main` by its own workflow once the repository is public and Pages is on.
