Release: 0.9.1

Release 0.9.1 speaks protocol 0.9, as 0.9.0 does, and changes descriptions, the layout of the documentation and tools
only: `make check` proves with `tools/wire_guard.py` that the generated headers, the vectors and the scenarios equal
`bridle-v0.9.0`, free text aside. No run was repeated for it; this list is the list of 0.9.0.

Protocol 0.9 changes names and descriptions only (`-names-only` in `bridle.ksy`), so this list rests on the runs of
release 0.8.0, as ADR 0012 allows: `make check` proves with `tools/names_guard.py` that the `.ksy`, the vectors, the
scenarios, the list of checks and the generated C++ headers equal `bridle-v0.8.0` once the renames are applied, and
each port passes the simulator conformance on the commit that speaks 0.9. The rows below are the rows of the 0.8.0 list under the new
check ids (`release/NOTES.md` has the mapping) and the new names; every run in them was made with the 0.8 firmware
named in the port's Version line.

**The one pass on hardware with the 0.9 firmware** that ADR 0012 asks for ran on 2026-11-27: Kite on Adafruit
ItsyBitsy nRF52840 Express, release build of Kite commit 37ca7c6, with a second co-processor (Kite on Seeed XIAO
nRF52840 with the Wio-SX1262, development build of the same commit) as the reference radio. That commit pins a build of
0.9.0 made before the release's review; the review changed comments, descriptions and tools, no code a firmware
compiles, so the firmware sources of the Kite commit that pins this release differ from 37ca7c6 in comments only.

- Passed in the pass: C1, C2, C3, C5, C6, C9, Q1, Q2, Q3, Q4, Q5, Q7, Q9.
- Q8 and Q10 failed in the pass and passed 3 of 3 runs afterwards. The pass was given the path loss of the 0.8 runs
  (64 dB); on this bench the boards stood closer, the port read the reference's carrier 12 to 14 dB above what that
  figure sets, and both checks judge a level. With 51 dB both pass.
- C4 failed in the pass and in the first run after it, and passed the next 12 runs (12 of 14). In the two failures 105
  and 106 of the 108 frames of the flood were accounted for as delivered or as dropped. The cause is not known. The 0.8
  runs passed this check (then C10) in the one run each board made, so they do not show whether 0.8 loses frames the
  same way.
- Not run in the pass: C7 (needs the second link on a UART adapter), C8 (needs a development build on the port), C10
  and the `gfsk_raw` checks (the board has one radio and it is not `gfsk_raw`), Q6 and the scenarios that need frames
  placed to the microsecond (simulator only).

A check passed on `hardware` ran on the board against a real reference; `simulator` means it passed on the port's
simulator build and could not run on that bench, for the reason given; `not applicable` means the port lacks the
capability the check needs, named in the reason, so the check is not part of its conformance (SPECIFICATION.md §11). Runs gives
the runs that passed and the runs made for a check run more than once, and is empty for a check run once. A run lost
to foreign traffic on the 2.4 GHz band (a judged frequency above the quiet limit before or after the run) was repeated
and is counted as repeated, not as passed.

Three runner limits found in those runs are still open, since this release changes no tool behaviour; none changes a
verdict below:

- With both a reference radio (`--ref-port`) and an external transmitter (`--ref-cmd`), F8 judges the external
  carrier's level with the reference radio's power overshoot (1 dB) instead of the external transmitter's (10 dB), and
  fails a carrier that is inside its window. F8 below comes from runs without the reference radio (external transmitter
  and watcher).
- The runner allows a link latency of 20 ms on a bench with an external transmitter and 60 ms on a bench with a
  reference radio, for the same serial link. One figure for one bench property is the fix.
- The runner takes one path loss for every frequency, and the path loss was measured at 2450 MHz only. On 2425 MHz the
  reference's carrier arrived 5 to 6 dB stronger than that figure sets it (Q10 on the XIAO below). A path loss per
  frequency, or a measurement at each judged frequency, is the fix.

## Kite on Adafruit ItsyBitsy nRF52840 Express

Version: Kite commit 1f1e8ca, release build (C8 on the development build of the same commit); `ready` reports `fw_version` 0.7.0-dev.9+g1f1e8ca, the firmware's own version counted from its last release tag, not the protocol version, which is 0.8
Date: 2026-11-26
Setup: reference radio: a second co-processor (Kite on Seeed XIAO nRF52840 with the Wio-SX1262), path loss 64 dB, measured at 2450 MHz before the runs

| Check | Level | Reason | Runs |
|---|---|---|---|
| C1 | hardware | | |
| C2 | hardware | | |
| C3 | hardware | | |
| C4 | hardware | | |
| C5 | hardware | | |
| C6 | hardware | | |
| C7 | simulator | needs the co-processor's second link | |
| C8 | hardware | development build, log level 4 | |
| C9 | hardware | | |
| C10 | not applicable | the port has one radio | |
| Q1 | hardware | | |
| Q2 | hardware | | |
| Q3 | hardware | | |
| Q4 | hardware | Intermittent. Of the passing runs, 3 started in quiet air on every judged frequency, 6 with at most 5 of 3000 readings at or above -63 dBm at the start. 5 failed, each by 1 frame missing from the 511 on the air: 3 were repeated (a judged frequency loud before or after), 2 in quiet air stand. With the reference on a development build, it counted the missing frame nowhere (rx_ok equal to the frames it reported, no rx_fcs_bad, rx_abort or rx_overflow); with the reference on a release build the losses remain (its counters were not read after the train). Cause not found. The runs use a 648 µs gap between strobe frames, above the shortest gap the port can place on time. | 9/14 |
| Q5 | hardware | | |
| Q6 | simulator | needs a reference radio that places frames to the µs | |
| Q7 | hardware | | |
| Q8 | hardware | Not observed and not judged: that the port sent nothing while the carrier was on (the reference radio cannot listen while it holds the carrier); that part is judged on the simulator build of the same commit, which passed Q8. | 12/12 |
| Q9 | hardware | | |
| Q10 | hardware | The reply bound (650 µs) is judged on the host's clock through the link's allowance, which a hardware run cannot separate from the port; it rests on the measurement on the co-processor's own clock (longest reply 508 µs). | 12/12 |
| F1 | not applicable | the port has no gfsk_raw radio | |
| F2 | not applicable | the port has no gfsk_raw radio | |
| F3 | not applicable | the port has no gfsk_raw radio | |
| F4 | not applicable | the port has no gfsk_raw radio | |
| F5 | not applicable | the port has no gfsk_raw radio | |
| F6 | not applicable | the port has no gfsk_raw radio | |
| F7 | not applicable | the port has no gfsk_raw radio | |
| F8 | not applicable | the port has no gfsk_raw radio | |
| F9 | not applicable | the port has no gfsk_raw radio | |
| F10 | not applicable | the port has no gfsk_raw radio | |

## Kite on Seeed XIAO nRF52840 with the Wio-SX1262

Version: Kite commit 1f1e8ca, release build (C8 on the development build of the same commit); `ready` reports `fw_version` 0.7.0-dev.9+g1f1e8ca, the firmware's own version counted from its last release tag, not the protocol version, which is 0.8
Date: 2026-11-26
Setup: reference radio: a second co-processor (Kite on Adafruit ItsyBitsy nRF52840 Express), path loss 64 dB, measured at 2450 MHz before the runs; external transmitter (--ref-cmd) for 868 MHz carriers; external watcher (--watch-cmd) for F8

| Check | Level | Reason | Runs |
|---|---|---|---|
| C1 | hardware | | |
| C2 | hardware | | |
| C3 | hardware | | |
| C4 | hardware | | |
| C5 | hardware | | |
| C6 | hardware | | |
| C7 | simulator | needs the co-processor's second link | |
| C8 | hardware | development build, log level 4 | |
| C9 | hardware | | |
| C10 | simulator | needs a reference radio that places frames to the µs | |
| Q1 | hardware | | |
| Q2 | hardware | | |
| Q3 | hardware | | |
| Q4 | hardware | Intermittent. Of the passing runs, 8 started in quiet air on every judged frequency, 12 with at most 5 of 3000 readings at or above -63 dBm at the start. 10 failed, by 1 to 8 frames missing from the 511 on the air: 9 were repeated (a judged frequency loud before or after), 1 in quiet air stands. With the reference on a development build, it counted the missing frames nowhere (rx_ok equal to the frames it reported, no rx_fcs_bad, rx_abort or rx_overflow); with the reference on a release build the losses remain (its counters were not read after the train). Cause not found. The runs use a 648 µs gap between strobe frames, above the shortest gap the port can place on time. | 20/30 |
| Q5 | hardware | | |
| Q6 | simulator | needs a reference radio that places frames to the µs | |
| Q7 | hardware | | |
| Q8 | hardware | Not observed and not judged: that the port sent nothing while the carrier was on (the reference radio cannot listen while it holds the carrier); that part is judged on the simulator build of the same commit, which passed Q8. | 16/16 |
| Q9 | hardware | | |
| Q10 | hardware | The 2 failures both read a median of -52 dBm for a -63 dBm carrier in the case right after a retune on 2425 MHz, against an upper edge of -53 dBm; every run reads that case at -53 or -52 dBm. The bench sets the carrier from a path loss measured at 2450 MHz only, and on 2425 MHz the carrier arrives 5 to 6 dB stronger. Both runs were repeated under the air rule, because the reference board read 2450 MHz above the quiet limit before the run (1 and 2 of 3000 readings at or above -63 dBm); the port read 2425 MHz quiet before and after both runs. The failures follow from the bench level, not from the air. The reply bound (650 µs) is judged on the host's clock through the link's allowance, which a hardware run cannot separate from the port; it rests on the measurement on the co-processor's own clock (longest reply 508 µs). | 15/17 |
| F1 | hardware | | |
| F2 | simulator | no reference radio on this bench that receives gfsk_raw | |
| F3 | simulator | no reference radio on this bench that receives gfsk_raw | |
| F4 | simulator | no reference radio on this bench that sends gfsk_raw | |
| F5 | simulator | no reference radio on this bench that sends gfsk_raw | |
| F6 | simulator | needs a reference radio that places frames to the µs | |
| F7 | simulator | no reference radio on this bench that sends gfsk_raw | |
| F8 | hardware | Runs with the external transmitter and watcher, without the reference radio. | 10/10 |
| F9 | simulator | the reply is placed from the observed tx_done, which needs a lockstep simulator | |
| F10 | hardware | Runs with the external transmitter, without the reference radio. The 2 failures were one late get_rssi reply each on the host's clock (28.5 and 31.0 ms, 21.1 ms allowed); the cause is likely the host's USB path, not proven: in the same run, quiet-air readings that no bound judges showed the same delay, and the board reported no fault, restart or link error. The reply bound (1100 µs) is judged on the host's clock through the link's allowance, which a hardware run cannot separate from the port; it rests on the measurement on the co-processor's own clock (longest reply 859 µs). | 29/31 |
