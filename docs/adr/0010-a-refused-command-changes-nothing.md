# ADR 0010: A refused command changes nothing

**Status:** Accepted

## Context

The specification said, command by command, what stays as it was after an error: a refused `set_params` applies nothing,
a refused `rx_scan` keeps the previous receive state, a `tx` that is too long sends nothing. For a refused `tx` it said
nothing about the radio's state except after `channel_busy`. A host that cannot tell whether a refusal left its radio
receiving has one safe reaction, which is to send `rx_on` after every failure. That is a command per refusal, a retune
the radio did not need, and an answer a host must handle in a state it did not expect. The io-homecontrol host that the
protocol was first ported for did exactly this.

## Options considered

- **State the effect per command and per error.** What the specification did. A new command or error would need its own
  sentence, and a port could not tell from the text whether a case that was not listed was free.
- **Leave the state after a refusal to the port.** A host then treats every refusal as "state unknown".
- **One general rule with its exceptions stated** (chosen).

## Decision

- **A command answered with `error` has changed nothing.** The radio's configuration, what it is doing and what it has
  queued are as they were: a radio that was receiving still receives on the same frequency, a scan keeps scanning, a
  command that waits still waits, a transmission in progress goes on, and nothing was sent. The rule is
  stated once, in SPECIFICATION.md §2.2, and the descriptions of single commands refer to it.
- **Two exceptions.** `error(channel_busy)`: the clear-channel check is part of the `tx`, so the `tx` has begun and the
  radio is then in RX on `freq_hz` if `then_rx` was set, and idle otherwise. `error(radio_fault)`: it always leaves the
  radio idle, unsolicited or as the answer to a command (stated once, with the error code in SPECIFICATION.md §3.2).
- **Conformance** (C9) checks it: on a radio that was receiving, a refusal by unsupported capability, `payload_too_long`
  and `out_of_range` leaves it receiving.

## Consequences

- A host never sends `rx_on` to repair a refusal, and a refusal costs no radio time.
- A port that idled the radio on some refusal has to change; a port whose checks run before any effect already conforms.
- A command that changes state before it can fail has to check first. That is the order of SPECIFICATION.md §2.2 already.
