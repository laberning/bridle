# ADR 0014: The conformance list counts the runs of a check

**Status:** Accepted, amends [ADR 0012](0012-nothing-is-released-that-no-port-has-passed-a-check-for.md) (the conformance list's rows), amended by [ADR 0017](0017-a-checks-repeated-series-may-be-carried-to-the-next-release.md) (Runs count a carried series)

## Context

A check that a release review runs many times on hardware can pass in most runs and fail in some: a frame lost in a
long train, a reply that came late on the host's clock. The review may still judge it `hardware` when the passing runs
hold and the failures are explained or bounded, but the counts then live in the reason text. The release check's
printout lists the `not passed` and `not applicable` rows only, so a reader of the printout does not see that a
`hardware` row had failed runs, and no tool can tell a count in prose from any other number.

## Options considered

- **Write such a check `not passed`.** It hides the passing runs and says the port never passed, which is not what the
  runs show.
- **Keep the counts in the reason.** The printout stays silent about failed runs, and a `hardware` row could claim a
  pass that no run had.
- **A Runs field per row, read by the release check** (chosen).

## Decision

- A row may carry Runs, a fourth column, as `<passed>/<made>` (for example `9/14`). A check run once leaves it empty,
  and so does a list without the column. The reason says what explains the failed runs.
- `tools/conformance_list.py` refuses a Runs value not written that way, one with no run made or more passed than made,
  and a `hardware` row whose Runs say that no run passed.
- The release check prints a third list, `passed with failed runs:`, naming every `hardware` or `simulator` row with
  fewer runs passed than made and its counts. A `not passed` row is in its own printout already, so it is not named
  again under a heading that says it passed.

## Consequences

- The release review sees every check whose level rests on some failed runs, with the counts, next to the `not passed`
  and `not applicable` rows.
- Whether the failures are explained well enough for the level is still the review's judgement.
- The field is part of the list's format, outside the checksummed release files, so it changes no release file.
