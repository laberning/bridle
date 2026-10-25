# ADR 0006: A host link claim expires

**Status:** Accepted

## Context

A co-processor that offers both bindings lets one link command it. Until 0.5 the first link with a valid
command kept the claim until the next reset. A board that a PC tool had opened over USB then refused the
host on the UART until someone reset it, and a board wired to a host without a reset line (the ESP32-C3 to
XIAO nRF52840 bench setup) could not be recovered at all. The UART has no close signal, so a dead host on the UART
looks the same as a quiet one; USB has one: closing a port drops DTR and RTS together.

## Options considered

- **Release on a USB close only.** Closing a PC tool is the common case and costs nothing, but a dead host on
  the UART would block USB for ever.
- **Expiry only.** Covers both bindings, but closing a PC tool would cost 60 s before the hub gets the board.
- **No change; keep the reset line.** The bench wiring has none.
- **Both** (chosen).

## Decision

- A USB host link whose host closes the port (DTR and RTS both low) is released at once, and the radios go idle.
  DTR low with RTS high is not a close: it is how a host that keeps the port open stops reading (the conformance
  runner's hold), so a close needs both lines.
- Any host link expires after 60 s without a valid command. Expired is not released: the old link stays the
  host link and keeps working until another link takes over, so a host that only listens loses nothing while
  nobody else talks.
- Only a valid `hello` takes a released or expired claim. Stray bytes or a half-open tool never take the board.
- A takeover resets the protocol state without a reboot (a transmission stopped without `tx_done`, radios idle
  and unconfigured, the queue emptied, `event_mask` at its boot value, the new link's counter at 0) and the
  `ready` that answers reports `reset_cause` `link_takeover` until the next reboot. The `stats` counters are
  kept.
- A host sends a command at least every 30 s, so a running host never reaches 60 s. A `link_in_use` in the middle
  of a session is a lost link, handled as any other (spec §7).

## Consequences

- Every host, the bench tools included, keeps a heartbeat during long waits; the session linter checks it (rule
  `heartbeat`).
- A tool that opens a USB port says `hello` before anything else, a `soft_reset` included: after the previous tool
  closed the port only a `hello` takes the board.
- A takeover costs the previous host its configuration. That host finds out with its next command, which gets
  `link_in_use`, and resynchronises: with a reset line it takes the board back at once, without one it retries.
- A reset still clears everything, so the old behaviour remains available wherever a reset line exists.
