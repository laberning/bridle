# ADR 0016: The link framing has no length field

**Status:** Accepted; the framing gains a leading delimiter and an empty frame is no frame by [ADR 0021](0021-a-frame-starts-with-a-delimiter-and-a-quiet-line.md), the length field stays closed

## Context

A link frame is `COBS(message) · 0x00` and a message ends in a CRC-16 over `msg_type · seq · body` (SPECIFICATION.md
§2.2). If the link loses bytes, two frames can lose the delimiter between them and read as one: COBS decodes such a
pair as the first message, a zero byte and the second message. A merged pair that is also a valid `set_params`, whose
CRC the merged bytes pass by chance, would be applied as a command the host never sent. A length field in the message,
or a check that the frame ends where the message's own length says, would close the case.

## Options considered

- **A length field in the message header.** It changes the first bytes of every message, so every vector, both codecs
  and every recording change, and a recording needs a migration step that re-encodes all its messages. The gain is a
  defence against a failure that has to pass a 16-bit CRC by chance.
- **A frame-end check without a field**, for example that a body ends where its fields end. Several messages have a
  fixed body and a merged frame is longer than any of them, but `set_params`, `tx` and `rx_scan` have lists and
  optional parts, so the check would catch some merges and not others.
- **Leave the framing as it is** (chosen).

## Decision

The framing stays as it is. A merged frame must pass the CRC-16 of the whole decoded message, so a given merge is
accepted about once in 65 000 merges, and a merge needs lost bytes on the link. The ports count such losses in
`stats.link_err` (§2.2); Kite has counted none since the receiver of its UART binding was fixed to never stop, which was
the cause of the losses it had. That is too small a gain for changing every message, every vector, both codecs and
every recording.

A later protocol version may take a length field when it changes the first bytes of the message for another reason.

## Consequences

- No message changes for this decision.
- An empty frame, two delimiters in a row, is no invalid frame and is not counted in `link_err` (ADR 0021). Only real
  invalid frames and lost input count.
- A host that sees `link_err` rise treats it as a link fault (SPECIFICATION.md §7), not as a rare case of the framing.
- The candidate stays closed: a report of a merged frame that was accepted reopens it with the capture that shows it.
