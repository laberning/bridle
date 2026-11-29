# ADR 0005: The specification is released from its own repository

**Status:** Accepted

## Context

A version must name one fixed state of the specification. Several implementations consume it: a host
driver, a co-processor firmware, and possibly a Python host that needs the codec as a package. Each
should carry only what it uses, not the source package, the Kaitai toolchain and the checks of the
specification itself.

## Options considered

- **The specification inside one implementation's repository, copied by git ref into the others.** Every
  consumer then holds the whole source package and runs the generator, and a version is a commit.
- **A package registry only.** Firmware has no use for a Python package; a codec header needs no
  registry.
- **A repository that publishes generated files** (chosen), the pattern of MAVLink: definitions,
  generator and their checks in one repository; each release publishes generated headers and a Python
  package; firmware consumes only the headers.

## Decision

- The repository is `laberning/bridle`, MIT-licensed, with no implementation's prefix in its file, format or code names.
- **Two versions.** The protocol version, `major.minor`, is written only in `bridle.ksy`; `ready` reports it and
  hosts check it. The release version, `major.minor.patch`, is written only in `pyproject.toml`; its
  major.minor is the protocol version and the patch number is free. Tooling, the conformance runner, the
  generators and editorial text change the patch number; a change to the wire or to the required behaviour
  changes the protocol version. A documentation edit therefore never needs a release, and a tooling change never
  needs a new protocol version.
- **Every release is a tag `bridle-v<major>.<minor>.<patch>`**, in the 0.y development phase too, equal to the
  release version. A tag never moves.
- **A guard keeps the two honest.** `make check` compares the tree with the nearest tag: within one protocol
  version the generated headers and the vectors and scenarios, free text aside, must equal the tag's. A wire change
  fails until the protocol version moves. The guard does not read normative prose; such a change is the next
  protocol minor all the same.
- **A release attaches** `bridle-cpp-<version>.zip` (the three headers and `BRIDLE_VERSION`, naming the tag, the
  protocol version and the SHA-256 of each header), `bridle_protocol-<version>-py3-none-any.whl` (distribution
  `bridle-protocol`, import name `bridle`) and `SHA256SUMS`. The wheel carries the code and the data files the
  tools read; the specification is not among them.
- **The files are byte-reproducible**: nothing in them depends on the commit, the clock, the machine or
  the zlib version. The sums are committed in `release/SHA256SUMS` before the tag, and the release job
  fails unless its build equals them. The files on GitHub are therefore the files consumers pinned. Between
  releases the sums are not maintained: the check builds the files without comparing them.
- **Consumers commit only the headers** (generated, marked "do not edit", updated by a script that
  checks the sums) and record the tag and the tagged commit in their own `BRIDLE_VERSION`. A script
  pins the wheel by URL and SHA-256 in their development requirements. A PyPI upload waits until a
  Python host exists; the distribution name already allows it.
- **The site** (the specification, the message diagrams, these decisions) follows `main` and is published to
  GitHub Pages by its own workflow once the repository is public.

## Consequences

- A consumer's build needs neither Java nor the Kaitai compiler; its CI installs one pinned wheel.
- A new release reaches a consumer as an ordinary reviewable commit that replaces three headers and two
  version files; a patch release of an unchanged protocol version leaves the headers as they were.
- Releasing is deliberate: set the version, build, commit `release/SHA256SUMS`, check, tag, push.
