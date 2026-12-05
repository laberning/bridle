# ADR 0020: An application refuses to enter a loader that does not serve its link

**Status:** Accepted, amends [ADR 0018](0018-the-loader-is-part-of-what-never-changes.md) (the application's `enter_loader` and its `ready`)

## Context

A loader is small and permanent. One that has no USB stack serves only the UART, while its application is usually
reachable over both. A host on the USB port that sends `enter_loader` gets an `ack`, the co-processor leaves USB for
a loader that cannot be reached there, and only a reset brings the application back. The specification said nothing
about which links a loader serves: the device capabilities describe the device, not the link a host is on.
A conformance run over USB did exactly that to a board, because its loader checks are part of the default run.

## Options considered

- **A flag of the conformance runner** (`--no-loader`). No protocol change, but the default run still strands a
  board, every project keeps its own list of safe scenarios, and any other host (an update tool on USB) has no way
  to know.
- **A device capability.** A capability describes the device; the answer depends on the link.
- **A fact in `ready`, and a refusal on the device** (chosen).

## Decision

- **An application with cap `loader_entry` states in every `ready` whether its loader serves the link that `ready`
  goes out on:** the info TLV `loader_link` (id `0x0A`, u8: 1 when it does, 0 when it does not). It is sent exactly
  when cap `loader_entry` is set, and a loader never sends it. Each `ready` describes its own link, so the boot
  `ready` may differ per link, and a `ready` in reply to `hello` describes the host link.
- **An application refuses `enter_loader` on a link its loader does not serve** with `error(unsupported)` naming the
  bit of `loader_entry`, the reply it gives without the cap, and reboots nothing ([ADR 0010](0010-a-refused-command-changes-nothing.md)).
  A wrong magic is still `malformed` first (§2.2). No host can strand a board, whether or not it read the TLV.
- **A host sends `enter_loader` only after a `ready` of its link said `loader_link` 1.** The conformance runner skips
  L1 to L4 and every scenario that needs `loader_entry` otherwise, with that reason, and runs everything else.
  C11 checks the refusal.
- **Nothing in the loader changes.** `loader_link` is an application TLV, outside what ADR 0018 freezes, and the
  loader's own `ready`, messages and image header stay as they are.

## Consequences

- A board whose loader serves only the UART stays in its application over USB, whoever the host is, and a default
  conformance run is safe on every link.
- The protocol 0.11 gains one info id and one rule; the change is made before 0.11 is released, so no version step
  is needed. A receiver ignores an unknown info TLV (§2), so a host of an earlier build is not broken by it.
- A port with a loader states the TLV per link: the one place that builds its `ready` takes the link it goes out on.
- A runner or host that finds `loader_entry` with no `loader_link` treats the link as not served, so nothing is sent
  that could strand the board; the `ready` check reports the missing TLV.
