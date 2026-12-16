# Bridle 0.12.0

Protocol 0.12. A host and a co-processor that speak 0.11 do not work with one that speaks 0.12: the rules below are
"must" and the version has to match exactly (section 10.1 of the specification). Flash the co-processor and update the
host together. A loader is the one exception: a host accepts it whatever its minor, so a 0.12 host can update a 0.11
co-processor through its loader.

What changed against 0.11.0:

- **A frame starts with a delimiter.** A link frame is `0x00 · COBS(message) · 0x00`, in both directions. A noise byte
  in front of a frame, such as a floating line gives while the other side resets, now ends at the leading delimiter as
  one dropped frame and the frame itself is read from a boundary. Before, the two were one invalid frame, and the
  loader's boot `ready`, the one message it sends by itself, was lost about one update in three on a board whose receiving
  pin was not pulled up. The codec is unchanged (`frame()` still gives `COBS(message) · 0x00`, and every vector's `wire_hex` keeps that form):
  the sender writes the delimiter in front (`link_bytes()` in the reference package). The vectors that carry the
  protocol version (`ready`, `fw_begin`) change for 0.12 alone.
- **An empty frame is no frame.** Two delimiters in a row are dropped and counted nowhere, `stats.link_err` included.
  Every receiver already behaved so; the specification says it now.
- **A sender holds its TX line idle for two character times** after it takes the pin, before its first byte, and **each
  side holds its RX line at the idle level** while the other side's TX may float (section 2.1). An internal pull-up is
  enough.
- **Every wait for a `ready` ends with `hello`** (section 8.1): after a start, a reset, `soft_reset`, `enter_loader`,
  `loader_exit` and `fw_end`, a host that sees no `ready` within 2 s sends `hello`, every 2 s. Section 3.3 and 8.7 point to it.
- **Check C12** reads every frame of a boot, a `hello`, a `get_stats` and a loader entry and exit and fails a
  co-processor that sends a frame without a delimiter of its own in front of it. The simulator control channel reports
  each frame with the delimiters in front of it (`frame LINK T HEX LEAD`, section 11.1).
- **The reference package** gains `StreamDeframer` (one rule for every reader: an empty frame is nothing) and
  `link_bytes()`; the runner, the stub co-processor and the fake world write the leading delimiter.
- **ADR 0021** records the decision and why the length field of ADR 0016 stays closed.

## Recordings

`bridle-session migrate` carries a 0.11 recording to 0.12: each application `ready` reports 0.12 and is encoded again
with its CRC. A loader's `ready` keeps its bytes. No other message changes: a recording holds decoded messages, which
have no delimiters.

## What a port does

- A co-processor puts `0x00` in front of every frame it sends, its loader's boot `ready` included, and holds its TX
  pin idle for two character times after it takes it, before the first byte.
- A co-processor and a host hold their RX pin at the idle level (an internal pull-up).
- A host sends `hello` after 2 s without a `ready`, in every wait for one, and puts `0x00` in front of its frames.
- A receiver drops an empty frame without counting it.

Kite on the ItsyBitsy nRF52840 and on the XIAO nRF52840 with the Wio-SX1262 passed C12 and every other 2.4 GHz and link check on hardware, over USB and over the UART, on 2026-12-16; `release/CONFORMANCE.md` lists each check.
