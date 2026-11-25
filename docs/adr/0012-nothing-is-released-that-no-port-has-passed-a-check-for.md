# ADR 0012: Nothing is released that no port has passed a check for

**Status:** Accepted

## Context

The specification grew two features that no port implements and no conformance check covers (ADR 0011), and a figure it
refers to can exist as a placeholder until someone measures it (the `get_rssi` reply bound, ADR 0009). Version 1.0 will
promise that a host accepts every minor of its major and that a code is deprecated, not removed. Everything that enters a
release before then is carried to 1.0 and beyond, so a feature that no port has ever run is a promise nobody has tested.

## Options considered

- **Release the specification as written and fix it later.** Before 1.0 a change may break compatibility (README §10.1),
  but every host and port built on the release pays for it, and the first port to implement the feature finds what the
  text left open.
- **A flag in the `.ksy` marking a code as experimental.** It makes the release carry an unchecked promise, and a host
  decides what to do with the flag.
- **A rule for releases** (chosen).

## Decision

- **Nothing is in a release that no port has passed a conformance check for.** A code, a capability, a param or a required
  behaviour enters the specification together with the check of README §11 that holds a port to it, and a release is cut
  only when at least one port has passed that check. Only a pass counts: a check that the runner reports as skipped (no
  reference radio, no external transmitter or watcher, no simulator) has not been passed. A feature that no port
  implements or that no check covers stays out, or is retired.
- **A check passes only when every part its criterion judges was observed and held.** This holds as well when external
  hooks (`--ref-cmd`, `--watch-cmd`) stand in for a reference radio; which parts a hook can observe is stated in README
  §11. A hook that failed, timed out or gave an unusable report did not observe its part: the check is reported as
  skipped, which is not a pass. A part that nothing on the bench could observe was not judged, and the result line
  names it; a part that was not judged has not been passed.
- **A release states every figure it refers to.** A figure that is not measured yet is a placeholder (today, the
  `-rssi-reply-us` of a profile is `pending`). `tools/check_spec.py` accepts the placeholder, and `tools/release.py`
  refuses to build a release while one is open, so a release cannot go out with an empty figure.

## Consequences

- A new feature costs its check and a port that passes it before it is released; in a development version it can be in
  `main` without being released.
- The first release after a placeholder is added is the one that carries the measured figure.
- A check that no available setup can run is a gap in the evidence, not a pass; the runner's external-transmitter hook
  (`--ref-cmd`, README §11) exists so that a check such as F10 can run on a board without a reference radio of its own band.
- The rule is a statement of what a release contains; no tool can decide that a port has passed a check, so a release
  review verifies it.
