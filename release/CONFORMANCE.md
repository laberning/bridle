Release: 0.10.0

Release 0.10.0 speaks protocol 0.10. Every row below rests on runs made with the 0.10 firmware named in the port's
Version line; none is carried from an earlier release (the reply-bound figures of Q10 and F10 are the exceptions, named in their rows). 0.10 adds `strobe_min_gap_us` to the radio descriptor: C9 on
both ports sent a strobe with a gap one µs below the stated 71 µs and got `out_of_range` naming `strobe`, and Q4 sent a
short train at exactly 71 µs, every slot within `strobe_jitter_us` of its time and none late (passed on both ports,
also in the runs counted under Q4).

A check passed on `hardware` ran on the board against a real reference; `simulator` means it passed on the port's
simulator build and could not run on that bench, for the reason given; `not applicable` means the port lacks the
capability the check needs, named in the reason, so the check is not part of its conformance (SPECIFICATION.md §11).
Runs gives the runs that passed and the runs made for a check run more than once, and is empty for a check run once.

**The 2.4 GHz air of this bench was loud.** Before every run the runner's air gate read 3000 `get_rssi` per board on
2450 MHz. In the readings stored before and after each run, 197 to 363 of them on the ItsyBitsy and 186 to 264 on the
XIAO were above -75 dBm (maximum -47 dBm), where the quiet limit of the earlier lists is 34. The gate did not clear in 15 minutes for the first series, which is recorded
and was not repeated. All later runs were made without waiting for quiet air, with the reading stored before and
after each run. A failed run on air that was loud before or after it was repeated as lost to a foreign signal, up to
five times; those runs are counted in Runs as failed runs, because no run started in quiet air and none of the failures
is shown to come from the air rather than the port. The release review accepted these runs as hardware passes: every
series of single checks ended in passing runs, and every failed run whose air was read afterwards was on air read as loud.

**No run of the whole suite passed in one go.** Six runs of the whole
suite with the ItsyBitsy as the port each ran every check and failed exactly one (Q4 three times, Q7, Q8, C4); every
other check passed in each of them and is counted in Runs below. The suite was then run as single checks, and Q4, C4,
Q8 and Q10 as series (C4 ten runs, the others three).

The 868 MHz runs of F8 and F10 (XIAO as the port) used a Heltec V3 (SX1262) as the external transmitter
(`--ref-cmd`) at 0 dBm, placed away from the port, and an RTL-SDR as the watcher (`--watch-cmd`), moved closer to the port after the first series (see F8).
Placed next to the port, the V3's carrier reached it at -55 dBm even at 0 dBm, where the checks need about -78 dBm;
those first attempts (one run of each check at 17 dBm and one at 0 dBm) failed for that level, not for the port, and
are counted in Runs as failed runs.

Three runner limits found in the 0.9 and earlier runs are still open, since this release changes no tool behaviour
that touches them: with both a reference radio and an external transmitter F8 judges the external carrier with the
reference radio's overshoot; the runner allows one latency for two bench properties; and the runner takes one path loss
for every frequency (here measured at 2450 MHz only; 2425 MHz measured 4 dB higher).

## Kite on Adafruit ItsyBitsy nRF52840 Express

Version: Kite commit da0d5c2, release build (C8 on the development build of the same commit); `ready` reports `fw_version` 0.9.0-dev.3+gda0d5c2, the firmware's own version counted from its last release tag, not the protocol version, which is 0.10. The commit that pins the release differs from it in the commit named in BRIDLE_VERSION only.
Date: 2026-11-29
Setup: reference radio: a second co-processor (Kite on Seeed XIAO nRF52840 with the Wio-SX1262, development build of the same commit), path loss 57 dB from the reference to the port, measured at 2450 MHz before the runs (54 dB the other way; 58 and 61 dB at 2425 MHz); the air gate did not clear and the runs were made without waiting for quiet air (see above)

| Check | Level | Reason | Runs |
|---|---|---|---|
| C1 | hardware | the six whole-suite runs and the single run | 7/7 |
| C2 | hardware | the six whole-suite runs and the single run | 7/7 |
| C3 | hardware | the six whole-suite runs and the single run | 7/7 |
| C4 | hardware | 2 of 17 runs accounted for 107 of the 108 flood frames (26 delivered, 81 counted as dropped); the loud air (see above) is not shown to be the cause; the cause is not known and is the open question of the earlier lists | 15/17 |
| C5 | hardware | the six whole-suite runs and the single run | 7/7 |
| C6 | hardware | the six whole-suite runs and the single run | 7/7 |
| C7 | simulator | needs the co-processor's second link |  |
| C8 | hardware | development build, log level 4 |  |
| C9 | hardware | the six whole-suite runs and the single run | 7/7 |
| C10 | not applicable | the port has one radio |  |
| Q1 | hardware | the six whole-suite runs and the single run | 7/7 |
| Q2 | hardware | the six whole-suite runs and the single run | 7/7 |
| Q3 | hardware | the six whole-suite runs and the single run | 7/7 |
| Q4 | hardware | Intermittent. 4 of 10 runs lost frames on the air: each run had 1 of the 511 frames missing (510 of 511 each time). The 2.4 GHz air was loud before every run (see above), so the loss is not shown to come from the air or from the port. With the reference on a development build the earlier lists found it counted nowhere; the cause is not found. The runs use a 648 µs gap between strobe frames, above the least gap the port states. | 6/10 |
| Q5 | hardware | the six whole-suite runs and the single run | 7/7 |
| Q6 | simulator | needs a reference radio that places frames to the µs |  |
| Q7 | hardware | 1 of 7 runs missed one strobe frame after the first in 1 of its 30 trains (trial 19). | 6/7 |
| Q8 | hardware | 2 of 10 runs: the quiet-channel case found the channel busy (-67 dBm), on loud air (see above). Not observed and not judged: that the port sent nothing while the carrier was on (the reference radio cannot listen while it holds the carrier); that part is judged on the simulator build of the same commit, which passed Q8. | 8/10 |
| Q9 | hardware | the six whole-suite runs and the single run | 7/7 |
| Q10 | hardware | The reply bound (650 µs) is judged on the host's clock through the link's allowance, which a hardware run cannot separate from the port; it rests on the measurement on the co-processor's own clock (longest reply 508 µs), made for the 0.8 list and not repeated with the 0.10 firmware. | 9/9 |
| F1 | not applicable | the port has no gfsk_raw radio |  |
| F2 | not applicable | the port has no gfsk_raw radio |  |
| F3 | not applicable | the port has no gfsk_raw radio |  |
| F4 | not applicable | the port has no gfsk_raw radio |  |
| F5 | not applicable | the port has no gfsk_raw radio |  |
| F6 | not applicable | the port has no gfsk_raw radio |  |
| F7 | not applicable | the port has no gfsk_raw radio |  |
| F8 | not applicable | the port has no gfsk_raw radio |  |
| F9 | not applicable | the port has no gfsk_raw radio |  |
| F10 | not applicable | the port has no gfsk_raw radio |  |

## Kite on Seeed XIAO nRF52840 with the Wio-SX1262

Version: Kite commit da0d5c2, release build (C8 on the development build of the same commit); `ready` reports `fw_version` 0.9.0-dev.3+gda0d5c2, the firmware's own version counted from its last release tag, not the protocol version, which is 0.10. The commit that pins the release differs from it in the commit named in BRIDLE_VERSION only.
Date: 2026-11-29
Setup: reference radio: a second co-processor (Kite on Adafruit ItsyBitsy nRF52840 Express, development build of the same commit), path loss 54 dB from the reference to the port, measured at 2450 MHz before the runs; external transmitter (--ref-cmd) and watcher (--watch-cmd) for the 868 MHz runs of F8 and F10 only, as above; the air gate did not clear and the runs were made without waiting for quiet air (see above)

| Check | Level | Reason | Runs |
|---|---|---|---|
| C1 | hardware |  |  |
| C2 | hardware |  |  |
| C3 | hardware |  |  |
| C4 | hardware |  | 10/10 |
| C5 | hardware |  |  |
| C6 | hardware |  |  |
| C7 | simulator | needs the co-processor's second link |  |
| C8 | hardware | development build, log level 4 |  |
| C9 | hardware |  |  |
| C10 | simulator | needs a reference radio that places frames to the µs |  |
| Q1 | hardware |  |  |
| Q2 | hardware |  |  |
| Q3 | hardware |  |  |
| Q4 | hardware | Intermittent. 1 of 4 runs lost frames on the air: the one failed run had 7 of the 511 frames missing (504 of 511). The 2.4 GHz air was loud before every run (see above), so the loss is not shown to come from the air or from the port. With the reference on a development build the earlier lists found it counted nowhere; the cause is not found. The runs use a 648 µs gap between strobe frames, above the least gap the port states. | 3/4 |
| Q5 | hardware |  |  |
| Q6 | simulator | needs a reference radio that places frames to the µs |  |
| Q7 | hardware |  |  |
| Q8 | hardware | Not observed and not judged: that the port sent nothing while the carrier was on (the reference radio cannot listen while it holds the carrier); that part is judged on the simulator build of the same commit, which passed Q8. | 3/3 |
| Q9 | hardware |  |  |
| Q10 | hardware | The reply bound (650 µs) is judged on the host's clock through the link's allowance, which a hardware run cannot separate from the port; it rests on the measurement on the co-processor's own clock (longest reply 508 µs), made for the 0.8 list and not repeated with the 0.10 firmware. | 3/3 |
| F1 | hardware |  |  |
| F2 | simulator | no reference radio on this bench that receives gfsk_raw |  |
| F3 | simulator | no reference radio on this bench that receives gfsk_raw |  |
| F4 | simulator | no reference radio on this bench that sends gfsk_raw |  |
| F5 | simulator | no reference radio on this bench that sends gfsk_raw |  |
| F6 | simulator | needs a reference radio that places frames to the µs |  |
| F7 | simulator | no reference radio on this bench that sends gfsk_raw |  |
| F8 | hardware | 2 runs failed with the V3 next to the port, its carrier read at -37 and -55 dBm against -78 dBm (see above). Then two series of 3. In the first, 1 run failed in the watcher, not the port: the port's one frame (about 6 ms) reached the SDR only 19 dB above its floor, 1 dB over the watcher's threshold, and a dip of 0.1 ms split it into two bursts (4.0 and 1.7 ms), counted as two transmissions. With the SDR moved closer to the port (the frame 51 dB above the floor) the second series passed 3 of 3 | 5/8 |
| F9 | simulator | the reply is placed from the observed tx_done, which needs a lockstep simulator |  |
| F10 | hardware | 2 runs failed with the V3 next to the port, the carrier read at -39 and -55 dBm against an upper edge of -58 dBm (see above). Then two series of 3, before and after the SDR was moved, all passed. The reply bound (1100 µs) is judged on the host's clock through the link's allowance (slowest reply 15.1 ms), which a hardware run cannot separate from the port; it rests on the measurement on the co-processor's own clock (longest reply 859 µs), made for the 0.8 list and not repeated with the 0.10 firmware. | 6/8 |
