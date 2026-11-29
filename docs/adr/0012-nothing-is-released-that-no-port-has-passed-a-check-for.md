# ADR 0012: Nothing is released that no port has passed a check for

**Status:** Accepted, amended by [ADR 0013](0013-a-check-a-port-has-no-capability-for-is-not-applicable.md) (the level `not applicable` in the conformance list), [ADR 0014](0014-the-conformance-list-counts-the-runs-of-a-check.md) (the Runs field) and [ADR 0017](0017-a-checks-repeated-series-may-be-carried-to-the-next-release.md) (a check's repeated series may be carried to the next release)

## Context

The specification grew two features that no port implements and no conformance check covers (ADR 0011), and a figure it
refers to can exist as a placeholder until someone measures it (the `get_rssi` reply bound, ADR 0009). Version 1.0 will
promise that a host accepts every minor of its major and that a code is deprecated, not removed. Everything that enters a
release before then is carried to 1.0 and beyond, so a feature that no port has ever run is a promise nobody has tested.

## Options considered

- **Release the specification as written and fix it later.** Before 1.0 a change may break compatibility (SPECIFICATION.md §10.1),
  but every host and port built on the release pays for it, and the first port to implement the feature finds what the
  text left open.
- **A flag in the `.ksy` marking a code as experimental.** It makes the release carry an unchecked promise, and a host
  decides what to do with the flag.
- **A rule for releases** (chosen).

## Decision

- **Two levels of evidence, named per check: "passed on hardware" and "passed on the simulator by a port's own code".** A
  check that the bench can run on hardware needs the hardware pass. A check that cannot run on hardware in principle, or
  not on the bench the release was checked on, may rest on the simulator pass, and the release's conformance list says
  so for each such check with the reason. A skip is never written as a pass. A feature with no pass of either kind is
  not in the release. A code, a capability, a param or a required behaviour enters the specification together with the
  check of SPECIFICATION.md §11 that holds a port to it.
- **A check passes only when every part its criterion judges was observed and held.** This holds as well when external
  hooks (`--ref-cmd`, `--watch-cmd`) stand in for a reference radio; which parts a hook can observe is stated in SPECIFICATION
  §11. A hook that failed, timed out or gave an unusable report did not observe its part: the check is reported as
  skipped. A part that nothing on the bench could observe was not judged, and the result line
  names it; a part that was not judged has not been passed.
- **A release that changes no byte and no required behaviour may rest on the runs of the release before it.** Such a
  release (new names, corrected descriptions) declares itself in the `.ksy` `meta` (`-names-only: true`). Three things
  then stand in for a new round of hardware runs. `tools/names_guard.py` proves, in `make check`, that the `.ksy`, the
  vectors, the scenarios, the list of checks and the generated C++ headers equal the earlier release's once the rename
  table of the migration step is applied. The port passes the simulator conformance on the commit that speaks the new
  names. And one pass of the checks runs on hardware with that firmware, on one board, to show that the renamed
  firmware runs on the chip, which the simulator does not execute. The conformance list of such a release repeats the
  earlier rows under the new names and says which runs they are; the one pass is recorded with it. A release without the declaration needs its own runs.
- **A release states every figure it refers to.** A figure that is not measured yet is a placeholder (the
  `-get-rssi-reply-us` of a profile can be `pending`). `tools/check_spec.py` accepts the placeholder, and `tools/release.py`
  refuses to build a release while one is open, so a release cannot go out with an empty figure.

## Consequences

- A new feature costs its check; in a development version it can be in `main` without being released.
- The first release after a placeholder is added is the one that carries the measured figure.
- A check that no available setup can run is a gap in the evidence; the runner's external-transmitter hook
  (`--ref-cmd`, SPECIFICATION.md §11) exists so that a check such as F10 can run on a board without a reference radio of its own band.
- Renaming things before the protocol is published does not cost a full bench round, so a wrong name is not kept
  because the release that fixes it would be expensive.
- The rule is a statement of what a release contains; no tool can decide that a port has passed a check, so a release
  review verifies it and writes the release's conformance list.
- The conformance list is `release/CONFORMANCE.md`. It names the release it belongs to, then has one table per port: the
  port's public name, the exact version or commit and the date of the runs, and for each check of SPECIFICATION.md §11 its level
  (`hardware`, `simulator` with the reason, or `not passed` with the reason). `make release-check` refuses a missing
  file, a list of another release, a check without a row and a level without its reason; it does not judge whether the
  pass is true.
- The list is committed with the release but is not one of the checksummed release files, so correcting it after
  a tag does not change the files that hosts and firmware pin; the pinned files carry the specification, and the list is
  the review's statement about it.
