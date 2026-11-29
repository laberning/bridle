# ADR 0017: A check's repeated series may be carried to the next release

**Status:** Accepted, amends [ADR 0012](0012-nothing-is-released-that-no-port-has-passed-a-check-for.md) (which runs a release rests on) and [ADR 0014](0014-the-conformance-list-counts-the-runs-of-a-check.md) (what the Runs field counts)

## Context

ADR 0012 lets a release rest only on runs of its own firmware, except for a release that changes no byte and no
required behaviour. A release review runs the suite once on hardware each way, then repeats the checks that judge a
level or count frames (C4, Q4, Q8, Q10, F8, F10) in series of several runs, because one run of them says little: a
frame lost in a long train, a reading lifted by a foreign signal. The series take most of the bench time, about two of
the three hours a release's checks took, and on 2.4 GHz they wait for quiet air on top. A release that changes one
scenario, some text and one refusal pays the same as one that rewrites the transmit path. That makes small
corrections expensive and pushes them into larger, later releases.

Most of a series is not about the release at all. When neither the check nor the port's code it exercises changed, a
new series repeats the evidence of the last one; the one hardware run of the new firmware is what shows that the
firmware still runs on the chip.

## Options considered

- **Run every series again for every release** (the rule until now). It is the safest, and it costs the same bench
  hours whatever the release changed.
- **Carry whole rows of unchanged checks, without a hardware run.** The firmware binary changes with every release
  (other code, the toolchain, the headers), and the simulator does not execute it on the chip, so nothing would show
  that the new firmware runs the check at all.
- **Carry a series when the check's definition is unchanged, judged by a tool alone.** A firmware change made for
  another feature can reach the check's code path (a change to the transmit timing reaches the frame count of C4),
  and nothing in the specification shows that.
- **Carry a series when the check and the port's code it exercises are unchanged, with one hardware run of the new
  firmware** (chosen).

## Decision

- **Every check still runs on hardware with the release's firmware**, once at least, on each port, wherever ADR 0012
  requires a hardware pass. That run must pass.
- **A check's repeated series may be carried from an earlier release** in place of a new series when all of these
  hold:
  - the check's entry in `conformance.yaml` and the vectors and scenarios it uses are unchanged since the release
    the series was made on, apart from the renames of a names-only migration (ADR 0012);
  - the port states that no code the check exercises changed between the firmware the series ran on and the
    release's firmware, and names both versions;
  - the series was made under the rules that hold now (the same setup and the same criterion).

  When any of them fails, the series is run again. A carried series may be carried again by a later release as long
  as all three conditions still hold relative to the firmware the series ran on.
- **The conformance list says what is carried.** The row's Runs count the release's own runs and the carried
  series together, and the reason gives them apart in the form `series <passed>/<made> carried from <release>
  (<port version>)`, so a carried failed run is still counted and still printed under `passed with failed runs:`
  (ADR 0014).
- **`tools/conformance_list.py` reads the form**: it refuses a carried series that names the release itself or a later
  one, and the release check prints every carried series in its own list for the review. No release uses this rule
  before the tool does.

## Consequences

- A release that touches little costs about the two suite passes on hardware and the series of the checks it
  changed, not every series again.
- Whether the port's code a check exercises changed is the review's judgement, like every pass (ADR 0012); the
  port's statement and its version diff are what the review reads. A port whose structure makes that unclear runs the
  series again.
- A series made with an unexplained failure carries that failure into the next release's Runs; it does not drop out
  because the series was not repeated.
- Carrying never replaces the hardware run of a release's own firmware, so a firmware that fails on the chip still
  fails the release.
