Release: 0.11.0

Release 0.11.0 speaks protocol 0.11. 0.11 adds a loader mode and the firmware update messages (`enter_loader`,
`fw_begin`, `fw_data`, `fw_end`, `loader_exit`), the `loader_link` TLV of `ready` and check C11 and L1 to L4; it changes
no radio behaviour. Each port ran the whole suite on the 0.11 firmware named in its Version line on 2026-12-05 and every
row rests on those runs, except the rows marked "Carried from the 0.10 list": those checks were run as series or with
the 868 MHz transmitter for 0.10 and were not repeated, because the 0.11 firmware changes the link and the loader, not
the radio code. Their text is the 0.10 text after the mark.

A check passed on `hardware` ran on the board against a real reference; `simulator` means it passed on the port's
simulator build and could not run on that bench, for the reason given; `not applicable` means the port lacks the
capability the check needs, named in the reason, so the check is not part of its conformance (SPECIFICATION.md §11).
Runs gives the runs that passed and the runs made for a check run more than once, and is empty for a check run once.

**The 2.4 GHz air of this bench was loud**, as for 0.10. Before each run the runner's air gate read 3000 `get_rssi` per
board on 2450 MHz; 222 to 228 of them on the ItsyBitsy were above -75 dBm (maximum -55 dBm), where the quiet limit of
the earlier lists is 34. The runs were made without waiting for quiet air, with the reading stored before each run.

The loader serves the UART link of both ports, not USB. The bench reaches the ItsyBitsy over USB only; the XIAO also
over its UART, through an ESP32-C3 that bridges the UART to the network. L1 and the loader scenarios that need no test
image ran on the XIAO over that UART; the checks that replace the application with a test image (L2 to L4) need a
simulated co-processor on every bench.

## Kite on Adafruit ItsyBitsy nRF52840 Express

Version: Kite commit eefe965, release build, behind loader 1.0.0; `ready` reports `fw_version` 0.10.0-dev.9+geefe965, the firmware's own version counted from its last release tag, not the protocol version, which is 0.11. The commit that pins the release differs from it in the commit named in BRIDLE_VERSION only.
Date: 2026-12-05
Setup: reference radio: a second co-processor (Kite on Seeed XIAO nRF52840 with the Wio-SX1262, development build of the same commit), path loss 52 dB from the reference to the port, measured at 2450 MHz before the runs; the air gate did not clear and the runs were made without waiting for quiet air. One whole-suite run (an earlier run with a path loss of 57 dB, the 0.10 figure, also passed every check and is not counted).

| Check | Level | Reason | Runs |
|---|---|---|---|
| C1 | hardware |  |  |
| C2 | hardware |  |  |
| C3 | hardware |  |  |
| C4 | hardware |  |  |
| C5 | hardware |  |  |
| C6 | hardware |  |  |
| C7 | simulator | needs the co-processor's second link |  |
| C8 | hardware | Carried from the 0.10 list (runs of 2026-11-29 on Kite da0d5c2): C8 needs a development build at log level 4; the 0.11 firmware changes the link and the loader, not the radio code, and this check was not repeated. development build, log level 4 |  |
| C9 | hardware |  |  |
| C10 | not applicable | the port has one radio |  |
| C11 | hardware |  |  |
| Q1 | hardware |  |  |
| Q2 | hardware |  |  |
| Q3 | hardware |  |  |
| Q4 | hardware | 510 of 510 frames, every 1000 µs; the intermittent loss of the 0.10 series (4 of 10 runs, one frame each) was not repeated as a series |  |
| Q5 | hardware |  |  |
| Q6 | simulator | needs a reference radio that places frames to the µs |  |
| Q7 | hardware |  |  |
| Q8 | hardware | Not observed and not judged: that the port sent nothing while the carrier was on (the reference radio cannot listen while it holds the carrier); that part is judged on the simulator build of the same commit, which passed Q8. |  |
| Q9 | hardware | 509 of 510 strobe frames counted in rx_short (the check allows a loss on the air), only the main frame reported |  |
| Q10 | hardware | The reply bound (650 µs) is judged on the host's clock through the link's allowance, which a hardware run cannot separate from the port; it rests on the measurement on the co-processor's own clock (longest reply 508 µs), made for the 0.8 list and not repeated. |  |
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
| L1 | simulator | the loader does not serve the USB link, the only link this bench reaches on the port; passed on the simulator build of the same commit |  |
| L2 | simulator | replaces the application with a test image that is not a program, which needs a simulated co-processor; passed on the simulator build of the same commit |  |
| L3 | simulator | replaces the application with a test image that is not a program, which needs a simulated co-processor; passed on the simulator build of the same commit |  |
| L4 | simulator | replaces the application with a test image that is not a program, which needs a simulated co-processor; passed on the simulator build of the same commit |  |

## Kite on Seeed XIAO nRF52840 with the Wio-SX1262

Version: Kite commit eefe965, release build, behind loader 1.0.0, for the USB runs; L1 on Kite commit 4d83fef, release build, behind loader 1.0.0, whose firmware sources equal eefe965's (eefe965 changes only the Bridle pin), installed over the UART through the loader; `ready` reports `fw_version` 0.10.0-dev.9+geefe965 (0.10.0-dev.7+g4d83fef), the firmware's own version counted from its last release tag, not the protocol version, which is 0.11. The commit that pins the release differs from eefe965 in the commit named in BRIDLE_VERSION only.
Date: 2026-12-05
Setup: reference radio: a second co-processor (Kite on Adafruit ItsyBitsy nRF52840 Express, development build of the same commit), path loss 49 dB from the reference to the port, measured at 2450 MHz before the runs; the air gate did not clear and the runs were made without waiting for quiet air. Three whole-suite runs over USB with a Heltec V3 (SX1262, 0 dBm) as the external transmitter and an RTL-SDR as the watcher; the V3 stood next to the port, so its carrier reached the port far above the level F8 and F10 set and both failed in every run (see F8 and F10); the fourth run lost the port when it re-enumerated at a reset and is not counted. L1 and the loader scenarios ran over the UART through the ESP32-C3 bridge, one default run.

| Check | Level | Reason | Runs |
|---|---|---|---|
| C1 | hardware |  | 3/3 |
| C2 | hardware |  | 3/3 |
| C3 | hardware |  | 3/3 |
| C4 | hardware | 1 of 3 runs: 26 frames delivered and 81 counted as dropped, not 108, on loud air (see above). | 2/3 |
| C5 | hardware |  | 3/3 |
| C6 | hardware |  | 3/3 |
| C7 | simulator | needs the co-processor's second link |  |
| C8 | hardware | Carried from the 0.10 list (runs of 2026-11-29 on Kite da0d5c2): C8 needs a development build at log level 4; the 0.11 firmware changes the link and the loader, not the radio code, and this check was not repeated. development build, log level 4 |  |
| C9 | hardware |  | 3/3 |
| C10 | simulator | needs a reference radio that places frames to the µs |  |
| C11 | hardware | also passed over the UART, where the loader serves the link | 3/3 |
| Q1 | hardware |  | 3/3 |
| Q2 | hardware |  | 3/3 |
| Q3 | hardware |  | 3/3 |
| Q4 | hardware | Intermittent. 1 of 3 runs lost frames on the air, on loud air (see above); the cause is not found, as in the 0.10 list. | 2/3 |
| Q5 | hardware |  | 3/3 |
| Q6 | simulator | needs a reference radio that places frames to the µs |  |
| Q7 | hardware |  | 3/3 |
| Q8 | hardware | Not observed and not judged: that the port sent nothing while the carrier was on (the reference radio cannot listen while it holds the carrier); that part is judged on the simulator build of the same commit, which passed Q8. | 3/3 |
| Q9 | hardware |  | 3/3 |
| Q10 | hardware | The reply bound (650 µs) is judged on the host's clock through the link's allowance, which a hardware run cannot separate from the port; it rests on the measurement on the co-processor's own clock (longest reply 508 µs), made for the 0.8 list and not repeated. | 3/3 |
| F1 | hardware |  | 3/3 |
| F2 | simulator | no reference radio on this bench that receives gfsk_raw |  |
| F3 | simulator | no reference radio on this bench that receives gfsk_raw |  |
| F4 | simulator | no reference radio on this bench that sends gfsk_raw |  |
| F5 | simulator | no reference radio on this bench that sends gfsk_raw |  |
| F6 | simulator | needs a reference radio that places frames to the µs |  |
| F7 | simulator | no reference radio on this bench that sends gfsk_raw |  |
| F8 | hardware | Carried from the 0.10 list (runs of 2026-11-29 on Kite da0d5c2): in the 0.11 runs the V3 stood next to the port and its carrier read -48 dBm against -78 dBm, as in the first 0.10 runs; the 0.11 firmware changes the link and the loader, not the radio code, and this check was not repeated at a level the check sets. 2 runs failed with the V3 next to the port, its carrier read at -37 and -55 dBm against -78 dBm (see above). Then two series of 3. In the first, 1 run failed in the watcher, not the port: the port's one frame (about 6 ms) reached the SDR only 19 dB above its floor, 1 dB over the watcher's threshold, and a dip of 0.1 ms split it into two bursts (4.0 and 1.7 ms), counted as two transmissions. With the SDR moved closer to the port (the frame 51 dB above the floor) the second series passed 3 of 3 | 5/8 |
| F9 | simulator | the reply is placed from the observed tx_done, which needs a lockstep simulator |  |
| F10 | hardware | Carried from the 0.10 list (runs of 2026-11-29 on Kite da0d5c2): in the 0.11 runs the V3 stood next to the port and its carrier read -54 dBm against an upper edge of -66 dBm, as in the first 0.10 runs; the 0.11 firmware changes the link and the loader, not the radio code, and this check was not repeated at a level the check sets. 2 runs failed with the V3 next to the port, the carrier read at -39 and -55 dBm against an upper edge of -58 dBm (see above). Then two series of 3, before and after the SDR was moved, all passed. The reply bound (1100 µs) is judged on the host's clock through the link's allowance (slowest reply 15.1 ms), which a hardware run cannot separate from the port; it rests on the measurement on the co-processor's own clock (longest reply 859 µs), made for the 0.8 list and not repeated with the 0.10 firmware. | 6/8 |
| L1 | hardware | over the UART, where the loader serves the link: enter_loader, the loader's ready, hello, loader_exit |  |
| L2 | simulator | replaces the application with a test image that is not a program, which needs a simulated co-processor; passed on the simulator build of the same commit |  |
| L3 | simulator | replaces the application with a test image that is not a program, which needs a simulated co-processor; passed on the simulator build of the same commit |  |
| L4 | simulator | replaces the application with a test image that is not a program, which needs a simulated co-processor; passed on the simulator build of the same commit |  |
