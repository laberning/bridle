# ADR 0021: A frame starts with a delimiter, and the line is quiet before it

**Status:** Accepted, amends [ADR 0016](0016-the-link-framing-has-no-length-field.md) (the framing and what counts as an invalid frame)

## Context

A link frame was `COBS(message) · 0x00`: a delimiter at the end only. A receiver that starts reading in the middle of a
stream, or that is handed a stray byte, cannot tell where the next frame begins until the delimiter that ends it, and a
stray byte in front of a frame becomes part of it: the two are one invalid frame and the message is lost.

This happens on a real board. While a co-processor resets or reboots, its transmit pin is not yet an output and floats,
and the host's receiving pin reads whatever the line picks up. A host that updated a co-processor's firmware over a
UART lost the loader's boot `ready`, the one message the loader sends on its own, in about one update in three: one byte
of noise (`02`) stood between the last delimiter and the `ready`, so the receiver read the noise and the `ready` as one
frame whose CRC failed. With the host's receiving pin pulled up, ten updates in ten worked. A noise byte can also pass
the CRC (about one noise frame in 65 000 would), and the host then reads a message that was never sent; only a quiet
line prevents that.

Every receiver already skips an empty frame, two delimiters in a row, and counts nothing for it. The specification did
not say so.

## Options considered

- **A length field** ([ADR 0016](0016-the-link-framing-has-no-length-field.md)). It does not help here: the noise byte
  would be read as the length. It changes every message, both codecs and every recording, so it stays closed.
- **A host-only fallback**: the host sends `hello` when the loader's `ready` does not come. It is right and is part of this
  decision (§8.1), but it does not protect a co-processor's reading of a command, a host's reading of an event after the
  noise, or any other first frame after a quiet time, and it costs a timeout.
- **A pull-up only**: each board configures its own pin. It cures the case measured, and it leaves the protocol to depend
  on a board's wiring and defaults that a host cannot know.
- **A leading delimiter, an idle gap and a defined idle level** (chosen).

## Decision

Protocol 0.12. Every rule is a "must" (`SPECIFICATION.md` §2.1, §2.2, §8.1):

- **A sender puts a `0x00` in front of every frame** as well as after it: `0x00 · COBS(message) · 0x00`. A noise byte
  that arrives before a frame then ends at the leading delimiter as one dropped frame, and the frame is read from a
  boundary. The codec is unchanged: `encode_frame()` still gives `COBS · 0x00`, so every vector and recording keeps its
  framing, and the sender writes the delimiter.
- **An empty frame is no frame.** A receiver drops it without a reply and counts it nowhere, `stats.link_err` included, so
  the leading delimiter never shows as a link fault ([ADR 0016](0016-the-link-framing-has-no-length-field.md) counts
  real invalid frames only).
- **A sender with a TX line holds it idle for at least two character times** after it takes the pin, before its first
  byte, so the receiver's UART is in step before the first frame.
- **Each side holds its RX line at the idle level** while the other side's TX may float. An internal pull-up is enough.
- **Every wait for a `ready` ends with `hello`** when the `ready` does not come (§8.1): the host's own start, a reset,
  `soft_reset`, `enter_loader`, `loader_exit` and `fw_end`. A loader answers `hello` already.
- **Conformance check C12** reads every frame of a boot, a `hello`, a `get_stats` and a loader entry and exit and fails
  on a frame without a delimiter of its own in front of it.

The rules are protocol 0.12 and not a patch of 0.11, because while the protocol is 0.y a host accepts a co-processor only
when both version numbers equal ([ADR 0018](0018-the-loader-is-part-of-what-never-changes.md), §10.1) and a "must" is a
change of required behaviour. A 0.12 host takes a 0.11 co-processor as a version refusal and still updates it through its
loader, whose message layout (§3.3) is stable and which ignores the new leading `0x00` of a host as an empty frame.

## Consequences

- A co-processor and a host of 0.12 work together; a 0.11 pair does not work with a 0.12 one, except for the update of a
  co-processor's firmware through its loader.
- A sender that omits the leading delimiter still works with every receiver that exists, because all skip the empty frame
  and lose only what noise would have cost; check C12 fails it.
- A receiver loses at most the frame the noise was part of, never the one after it. The noise frame that passes the CRC
  stays possible on a floating line: the idle level of §2.1 is what prevents it.
- The simulator control channel reports each frame with the delimiters it wrote in front of it (§11.1), which C12 reads.
- Recordings migrate by a step that moves the version a `ready` reports.
