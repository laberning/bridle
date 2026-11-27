# ADR 0002: Every command gets exactly one reply

**Status:** Accepted

## Context

A host that sends a command and hears nothing cannot tell a refusal from a loss. If `rx_on`, `rx_scan`
and `idle` drew no reply, a refused `rx_scan` would be read as a stale message, the host would believe
it is scanning and listen to nothing until its next `tx`, and a command lost on the UART would vanish
the same way. A `set_params` that answered one bad TLV with an `error`, applied the rest and then sent a
`params_ack` would give two replies to one command and leave the radio half configured. If replies and
events were told apart by a list each implementation keeps, and `out_of_range` named a field by an index
each implementation writes down by hand, a field inserted into a command would renumber them silently.

## Options considered

- **Acknowledge only what has an effect worth confirming, and track the rest on the host.** A host that
  tracks "I asked, so it happens" cannot tell a refusal from a loss. One reply per command costs a few
  bytes per hop and gives every implementation the same simple rule.
- **Partial `set_params`.** It applies what it can, so the host must read the echo of every TLV to know
  the radio's state, and a refused configuration looks half done. Atomic is easier to reason about on
  both sides. The price is compatibility after 1.0: a newer host's new param makes an older
  co-processor refuse the whole configuration, which the host rule below contains.
- **A direction flag in the header, or per-type tables, instead of type ranges.** A flag costs a bit
  that every message carries; tables are what the hand-written lists were. Ranges cost nothing on the
  wire and generate to a one-line function.

## Decision

1. **Every command gets exactly one reply naming its `cmd_seq`**: its specific reply, `ack`, or
   `error`. `rx_on`, `rx_scan`, `idle`, `soft_reset` and `enter_bootloader` answer `ack`; the last two
   answer before they reboot. Replies leave in command order, except that a `tx_done` follows its
   transmission, so a host may match unawaited replies first-in, first-out.
2. **`set_params` is atomic.** The co-processor checks every TLV on a staged copy, in order, including
   whether the chip can take the value. Either all apply and one `params_ack` echoes them, or none
   applies and one `error` names the first bad TLV. A host sends a param only to a co-processor whose
   `proto_minor` defines it.
3. **Message types carry their direction**: `0x01–0x7F` commands, `0x80–0xBF` replies (the body starts
   with `cmd_seq`), `0xC0–0xFF` events. The direction functions, `is_known_command()`, every command
   field's index (`out_of_range` names it) and the fixed size of every reply and event are generated
   from the `.ksy` for each implementation.
4. **`get_rssi` has its own error.** `not_receiving` means a configured radio is neither receiving nor
   transmitting; `radio_busy` means only that the radio is transmitting.
5. The names, registries and size bounds that freeze at 1.0 are settled: `rx_abort(bad_phr)`, error
   codes numbered 1 to 12, `ready.mcu` naming the MCU only, one `chip` registry, `fw_version`
   and `board` at most 32 bytes. A retired message type (`0x0B`) is never reused and is answered
   `unknown_type`.

## Consequences

- A refused configuration is read at once, with the TLV it names, instead of after a timeout.
- A host keeps a small table of unawaited commands and matches each `ack` or `error` against its head;
  a lost or overtaking reply is detectable, so the host can resynchronize the link.
- A co-processor that is busy longer than the host's acknowledgement timeout for a single `rx_on` is
  resynchronized by the host.
- A co-processor applies a `set_params` in one critical section; the section's length is its own
  concern and is bounded by the chip.
