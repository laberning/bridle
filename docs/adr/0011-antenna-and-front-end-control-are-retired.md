# ADR 0011: Antenna and front-end control are retired

**Status:** Accepted

## Context

Version 0.7 defines the params `antenna` (`0x05`: fixed A, fixed B, diversity) and `fem_mode` (`0x06`: off, auto), and the
radio capabilities `antenna_diversity` and `fem_control` that announce them. No port offers either capability and no
conformance check covers them. The specification itself says that board-level settings such as the PA selection, the RF
switch wiring and the TCXO voltage are not params but belong in the firmware's board definition. A host never sends the
params, because it has no capability to test for.

## Options considered

- **Keep them.** They would stay in every host's tables and in every release without any port having passed a check
  for them. [ADR 0012](0012-nothing-is-released-that-no-port-has-passed-a-check-for.md) says what a release does with that.
- **Delete the codes.** A later version could give `0x05`, `0x06` and bits 4 and 5 another meaning, and a recording or a
  host of an older version would then mean something else by them.
- **Retire them** (chosen), by the rule that already holds for a retired message type.

## Decision

- The params `antenna` and `fem_mode` and the capability bits `antenna_diversity` (bit 4) and `fem_control` (bit 5) are
  retired in 0.8. They leave the enums and are listed in the `.ksy`'s `meta` under `-retired` (`param_id` and `radio_cap`),
  where `tools/check_spec.py` keeps them out of every enum. The two bits stay in `radio_caps` as `retired_4` and
  `retired_5`, so no later capability takes their numbers.
- A `set_params` that carries a retired id is answered `error(unsupported)` naming it, like any unknown param; C5 checks
  it. A co-processor sends a retired capability bit as 0, and a host ignores it.
- The tables of SPECIFICATION.md §3.2 and §4 show each retired code as a row, as §3.1 does for a retired message type.
- The vendor range `0x80–0xFF` stays free for a board that needs a host switch, and a switch of that kind is a vendor
  param, not a standard one.
- A migration of a session recording from 0.7 refuses one that carries the retired params or capabilities, naming the message.

## Consequences

- The specification lists nothing a host cannot rely on.
- A retired code can be given back to no one: a later feature uses a new id.
- A recording that pins a use of the retired params has to be re-recorded or retired with a note, as ADR 0007 says.
