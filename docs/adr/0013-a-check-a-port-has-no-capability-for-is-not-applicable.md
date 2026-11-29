# ADR 0013: A check a port has no capability for is not applicable

**Status:** Accepted, amends [ADR 0012](0012-nothing-is-released-that-no-port-has-passed-a-check-for.md) (the levels of the conformance list)

## Context

The release's conformance list has one row per port for every check of SPECIFICATION.md §11, with the level `hardware`,
`simulator` or `not passed` (ADR 0012). Many checks hold only a port that has a capability: a radio of the check's
profile (every C check but the common ones needs an 802.15.4 radio, every F check a `gfsk_raw` radio), a capability the
check's name gives (`cca`, `usb_cdc`), or two radios (C10). A port with an 802.15.4 radio alone has eleven checks it
cannot run. Written as `not passed`, they stand in the release check's printout next to the checks a port could have
passed and did not, and a reader has to tell the two apart from the reasons.

## Options considered

- **Keep `not passed` with a reason such as "does not apply".** The printout of `not passed` rows, which exists so the
  review weighs each one, then mixes gaps in the evidence with checks that have nothing to judge.
- **Leave the rows out.** The list then cannot be told apart from one that forgot a check, which is what the release
  check refuses.
- **A fourth level, `not applicable`** (chosen), held to the capabilities §11 states.

## Decision

- A row may have the level `not applicable` when the check needs a capability the port lacks. Its reason names the
  capability: the radio of the check's profile (`802.15.4 radio`, `gfsk_raw radio`), a capability in the check's name
  (`cca`, `usb_cdc`), or `one radio` for a check that needs two. C10 also does not apply to a port that has
  `concurrent_radios` (its name excludes such a port), so a reason may name that capability instead.
- `tools/conformance_list.py` derives what each check needs from `conformance.yaml` (its group and the "only with"
  part of its name). It refuses `not applicable` for a check that needs no capability, and a reason that names none of
  the ones the check needs, as a whole word.
- The release check prints the `not applicable` rows under their own heading, apart from the `not passed` ones.

## Consequences

- The `not passed` printout holds only the checks a port could have passed and did not.
- Whether the port really lacks the capability is for the release review to judge, as with every level; the tool
  checks that the reason names one.
- The level is part of the list's format, which is outside the checksummed release files, so it changes no release
  file.
