Release: 0.10.0

Release 0.10.0 speaks protocol 0.10. Every row below rests on runs made with the 0.10 firmware named in the port's
Version line; none is carried from an earlier release. 0.10 adds `strobe_min_gap_us` to the radio descriptor: C9 on
both ports sent a strobe with a gap one µs below the stated 71 µs and got `out_of_range` naming `strobe`, and Q4 sent a
short train at exactly 71 µs, every slot within `strobe_jitter_us` of its time and none late (passed on both ports,
also in the runs counted under Q4).

A check passed on `hardware` ran on the board against a real reference; `simulator` means it passed on the port's
simulator build and could not run on that bench, for the reason given; `not applicable` means the port lacks the
capability the check needs, named in the reason, so the check is not part of its conformance (SPECIFICATION.md §11).
Runs gives the runs that passed and the runs made for a check run more than once, and is empty for a check run once.

**The 2.4 GHz air of this bench was loud.** Before every run the runner's air gate read 3000 `get_rssi` per board on
2450 MHz: 200 to 240 of them on the ItsyBitsy and 48 to 52 on the XIAO were above -75 dBm (maximum -49 dBm), where the
quiet limit of the earlier lists is 34. The gate did not clear in 15 minutes for the first series, which is recorded
and was not repeated. All later runs were made without waiting for quiet air, with the reading stored before and
after each run. A failed run on air that was loud before or after it was repeated as lost to a foreign signal, up to
five times; those runs are counted in Runs as failed runs, because no run started in quiet air and none of the failures
is shown to come from the air rather than the port.

**The full suite in one run could not be completed.** The runner stops a run at its first failure. Five runs of the
whole suite with the ItsyBitsy as the port each stopped at another check (Q4 twice, Q7, Q8, C4); the checks that ran
before the failure passed and are counted below. The suite was then run as single checks, and Q4, C4, Q8 and Q10 as
series (C4 ten runs, the others three).

Runs not made: the series of F8 and F10 on 868 MHz. The Heltec V3 carrier reaches the XIAO at -55 dBm at its lowest
power (0 dBm; -37 dBm at the default 17 dBm), where the checks need about -78 dBm, and the bench has no attenuator or
distance to change that. F8 failed with `channel_busy` reporting -55 dBm for a -78 dBm carrier, F10 with a median of
-55 dBm against an upper edge of -58 dBm, both in the first run; neither says anything about the port.

Three runner limits found in the 0.9 and earlier runs are still open, since this release changes no tool behaviour
that touches them: with both a reference radio and an external transmitter F8 judges the external carrier with the
reference radio's overshoot; the runner allows one latency for two bench properties; and the runner takes one path loss
for every frequency (here measured at 2450 MHz only; 2425 MHz measured 4 dB higher).

## Kite on Adafruit ItsyBitsy nRF52840 Express

Version: Kite commit da0d5c2, release build (C8 on the development build of the same commit); `ready` reports `fw_version` 0.9.0-dev.3+gda0d5c2, the firmware's own version counted from its last release tag, not the protocol version, which is 0.10. The commit that pins the release differs from it in the commit named in BRIDLE_VERSION only
Date: 2026-11-29
Setup: reference radio: a second co-processor (Kite on Seeed XIAO nRF52840 with the Wio-SX1262, development build of the same commit), path loss 57 dB from the reference to the port, measured at 2450 MHz before the runs (54 dB the other way; 58 and 61 dB at 2425 MHz); the air gate did not clear and the runs were made without waiting for quiet air (see above)

| Check | Level | Reason | Runs |
|---|---|---|---|
| C1 | hardware |  |  |
| C2 | hardware |  |  |
| C3 | hardware |  |  |
| C4 | hardware | 2 of 17 runs accounted for 107 of the 108 flood frames (26 delivered, 81 counted as dropped); the loud air (see above) is not shown to be the cause; the cause is not known and is the open question of the earlier lists | 15/17 |
| C5 | hardware |  |  |
| C6 | hardware |  |  |
| C7 | simulator | needs the co-processor's second link |  |
| C8 | hardware | development build, log level 4 |  |
| C9 | hardware |  |  |
| C10 | not applicable | the port has one radio |  |
| Q1 | hardware |  |  |
| Q2 | hardware |  |  |
| Q3 | hardware |  |  |
| Q4 | hardware | Intermittent. 4 of 10 runs lost frames on the air: each run had 1 of the 511 frames missing (510 of 511 each time). The 2.4 GHz air was loud before every run (see above), so the loss is not shown to come from the air or from the port. With the reference on a development build the earlier lists found it counted nowhere; the cause is not found. The runs use a 648 µs gap between strobe frames, above the least gap the port states. | 6/10 |
| Q5 | hardware |  |  |
| Q6 | simulator | needs a reference radio that places frames to the µs |  |
| Q7 | hardware | 1 of 7 runs missed one strobe frame after the first in 1 of its 30 trains (trial 19). | 6/7 |
| Q8 | hardware | 2 of 10 runs: the quiet-channel case found the channel busy (-67 dBm), on loud air (see above). Not observed and not judged: that the port sent nothing while the carrier was on (the reference radio cannot listen while it holds the carrier); that part is judged on the simulator build of the same commit, which passed Q8. | 8/10 |
| Q9 | hardware |  |  |
| Q10 | hardware | The reply bound (650 µs) is judged on the host's clock through the link's allowance, which a hardware run cannot separate from the port; it rests on the measurement on the co-processor's own clock (longest reply 508 µs). | 9/9 |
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

Version: Kite commit da0d5c2, release build (C8 on the development build of the same commit); `ready` reports `fw_version` 0.9.0-dev.3+gda0d5c2, the firmware's own version counted from its last release tag, not the protocol version, which is 0.10. The commit that pins the release differs from it in the commit named in BRIDLE_VERSION only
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
| Q4 | hardware | Intermittent. 1 of 4 runs lost frames on the air: each run had 1 of the 511 frames missing (504 of 511 in the one failed run). The 2.4 GHz air was loud before every run (see above), so the loss is not shown to come from the air or from the port. With the reference on a development build the earlier lists found it counted nowhere; the cause is not found. The runs use a 648 µs gap between strobe frames, above the least gap the port states. | 3/4 |
| Q5 | hardware |  |  |
| Q6 | simulator | needs a reference radio that places frames to the µs |  |
| Q7 | hardware |  |  |
| Q8 | hardware | Not observed and not judged: that the port sent nothing while the carrier was on (the reference radio cannot listen while it holds the carrier); that part is judged on the simulator build of the same commit, which passed Q8. | 3/3 |
| Q9 | hardware |  |  |
| Q10 | hardware | The reply bound (650 µs) is judged on the host's clock through the link's allowance, which a hardware run cannot separate from the port; it rests on the measurement on the co-processor's own clock (longest reply 508 µs). | 3/3 |
| F1 | hardware |  |  |
| F2 | simulator | no reference radio on this bench that receives gfsk_raw |  |
| F3 | simulator | no reference radio on this bench that receives gfsk_raw |  |
| F4 | simulator | no reference radio on this bench that sends gfsk_raw |  |
| F5 | simulator | no reference radio on this bench that sends gfsk_raw |  |
| F6 | simulator | needs a reference radio that places frames to the µs |  |
| F7 | simulator | no reference radio on this bench that sends gfsk_raw |  |
| F8 | simulator | not run on hardware on the bench of the release: the Heltec V3 carrier arrives at the XIAO at -55 dBm at its lowest power, the check needs about -78 dBm, and the bench has no attenuator; the one run failed for that level, not for the port |  |
| F9 | simulator | the reply is placed from the observed tx_done, which needs a lockstep simulator |  |
| F10 | simulator | not run on hardware on the bench of the release: the carrier level, as for F8 (median -55 dBm against an upper edge of -58 dBm in the one run) |  |
