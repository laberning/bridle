Release: 0.12.0

Release 0.12.0 speaks protocol 0.12. 0.12 changes the link framing: every frame starts with a `0x00` as well as ending
with one, a sender holds its TX line idle for two character times after taking it, an empty frame is no frame, and each
side holds its RX line at the idle level (SPECIFICATION.md §2.1, §2.2, ADR 0021); it adds check C12 and changes no radio
behaviour. Each port ran every check below marked `hardware` on the firmware named in its Version line on 2026-12-16,
each check as its own run, plus one default run over the port's UART; the rows marked "Carried from the 0.11 list" were
not repeated, for the reason they give.

A check passed on `hardware` ran on the board against a real reference; `simulator` means it passed on the port's
simulator build and could not run on that bench, for the reason given; `not applicable` means the port lacks the
capability the check needs, named in the reason, so the check is not part of its conformance (SPECIFICATION.md §11).
Runs gives the runs that passed and the runs made for a check run more than once, and is empty for a check run once.

**The 2.4 GHz air of this bench was loud**, as for 0.11. Before each air check the runner's air gate read 3000
`get_rssi` per board on 2450 MHz (maximum -54 to -55 dBm); the runs were made without waiting for quiet air, with the
reading stored before each run.

Both ports were reached over USB and over their UART, each through an ESP32 that bridges the UART to the network (an
ESP32-C3 for the XIAO, an ESP32 stacked under the ItsyBitsy); the bridges hold their RX line up. Over the UART, C12
judged the frames of boot, `hello`, loader entry and exit, and the `boot_handshake` scenario passed on both ports. The
checks that replace the application with a test image (L2 to L4) need a simulated co-processor on every bench.

## Kite on Adafruit ItsyBitsy nRF52840 Express

Version: Kite commit 378c819, release build, behind loader 1.1.0; `ready` reports `fw_version` 0.11.0-dev.4+gaeb077a.dirty, the firmware's own version counted from its last release tag, not the protocol version, which is 0.12. The runs used the working tree that became that commit. The release commit differs from it only in the pin of the Bridle release (BRIDLE_VERSION and the wheel pin) and in the links of its docs, which now point at this tag; the firmware sources are the same.
Date: 2026-12-16
Setup: reference radio: a second co-processor (Kite on Seeed XIAO nRF52840 with the Wio-SX1262, development build of the same commit), path loss 56 dB from the reference to the port, measured at 2450 MHz before the runs; the air gate did not clear and the runs were made without waiting for quiet air.

| Check | Level | Reason | Runs |
|---|---|---|---|
| C1 | hardware |  |  |
| C2 | hardware |  |  |
| C3 | hardware |  |  |
| C4 | hardware |  |  |
| C5 | hardware |  |  |
| C6 | hardware |  |  |
| C7 | hardware | USB as the first link, the UART (through a TCP-to-UART bridge) as the second |  |
| C8 | hardware | Carried from the 0.11 list (runs of 2026-12-05 on Kite eefe965): C8 needs a development build at log level 4; 0.12 changes the link framing only, not the radio code, and this check was not repeated. The 0.11 row: Carried from the 0.10 list (runs of 2026-11-29 on Kite da0d5c2): C8 needs a development build at log level 4; the 0.11 firmware changes the link and the loader, not the radio code, and this check was not repeated. development build, log level 4 |  |
| C9 | hardware |  |  |
| C10 | not applicable | the port has one radio |  |
| C11 | hardware | also passed over the UART, where the loader serves the link |  |
| C12 | hardware | over USB (boot, hello) and over the UART (boot, hello, loader entry and exit): every frame with its own 0x00 in front |  |
| Q1 | hardware |  |  |
| Q2 | hardware |  |  |
| Q3 | hardware |  |  |
| Q4 | hardware | 510 of 510 frames, every 1000 µs |  |
| Q5 | hardware |  |  |
| Q6 | simulator | needs a reference radio that places frames to the µs |  |
| Q7 | hardware |  |  |
| Q8 | hardware | Not observed and not judged: that the port sent nothing while the carrier was on (the reference radio cannot listen while it holds the carrier); that part is judged on the simulator build of the same commit, which passed Q8. |  |
| Q9 | hardware | 510 of 510 strobe frames counted in rx_short, only the main frame reported |  |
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
| L1 | hardware | over the UART, where the loader serves the link: enter_loader, the loader's ready, hello, loader_exit |  |
| L2 | simulator | replaces the application with a test image that is not a program, which needs a simulated co-processor; passed on the simulator build of the same commit |  |
| L3 | simulator | replaces the application with a test image that is not a program, which needs a simulated co-processor; passed on the simulator build of the same commit |  |
| L4 | simulator | replaces the application with a test image that is not a program, which needs a simulated co-processor; passed on the simulator build of the same commit |  |

## Kite on Seeed XIAO nRF52840 with the Wio-SX1262

Version: Kite commit 378c819, release build, behind loader 1.1.0; `ready` reports `fw_version` 0.11.0-dev.4+gaeb077a.dirty, the firmware's own version counted from its last release tag, not the protocol version, which is 0.12. The runs used the working tree that became that commit. The release commit differs from it only in the pin of the Bridle release (BRIDLE_VERSION and the wheel pin) and in the links of its docs, which now point at this tag; the firmware sources are the same.
Date: 2026-12-16
Setup: reference radio: a second co-processor (Kite on Adafruit ItsyBitsy nRF52840 Express, development build of the same commit), path loss 53 dB from the reference to the port, measured at 2450 MHz before the runs; the air gate did not clear and the runs were made without waiting for quiet air. No 868 MHz transmitter or SDR was used.

| Check | Level | Reason | Runs |
|---|---|---|---|
| C1 | hardware |  |  |
| C2 | hardware |  |  |
| C3 | hardware |  |  |
| C4 | hardware |  |  |
| C5 | hardware |  |  |
| C6 | hardware |  |  |
| C7 | hardware | USB as the first link, the UART (through a TCP-to-UART bridge) as the second |  |
| C8 | hardware | Carried from the 0.11 list (runs of 2026-12-05 on Kite eefe965): C8 needs a development build at log level 4; 0.12 changes the link framing only, not the radio code, and this check was not repeated. The 0.11 row: Carried from the 0.10 list (runs of 2026-11-29 on Kite da0d5c2): C8 needs a development build at log level 4; the 0.11 firmware changes the link and the loader, not the radio code, and this check was not repeated. development build, log level 4 |  |
| C9 | hardware |  |  |
| C10 | simulator | needs a reference radio that places frames to the µs |  |
| C11 | hardware | also passed over the UART, where the loader serves the link |  |
| C12 | hardware | over USB (boot, hello) and over the UART (boot, hello, loader entry and exit): every frame with its own 0x00 in front |  |
| Q1 | hardware |  |  |
| Q2 | hardware |  |  |
| Q3 | hardware |  |  |
| Q4 | hardware | 510 of 510 frames, every 1000 µs |  |
| Q5 | hardware |  |  |
| Q6 | simulator | needs a reference radio that places frames to the µs |  |
| Q7 | hardware |  |  |
| Q8 | hardware | Not observed and not judged: that the port sent nothing while the carrier was on (the reference radio cannot listen while it holds the carrier); that part is judged on the simulator build of the same commit, which passed Q8. |  |
| Q9 | hardware | 510 of 510 strobe frames counted in rx_short, only the main frame reported |  |
| Q10 | hardware | The reply bound (650 µs) is judged on the host's clock through the link's allowance, which a hardware run cannot separate from the port; it rests on the measurement on the co-processor's own clock (longest reply 508 µs), made for the 0.8 list and not repeated. |  |
| F1 | hardware | over the UART: every value echoed |  |
| F2 | simulator | no reference radio on this bench that receives gfsk_raw |  |
| F3 | simulator | no reference radio on this bench that receives gfsk_raw |  |
| F4 | simulator | no reference radio on this bench that sends gfsk_raw |  |
| F5 | simulator | no reference radio on this bench that sends gfsk_raw |  |
| F6 | simulator | needs a reference radio that places frames to the µs |  |
| F7 | simulator | no reference radio on this bench that sends gfsk_raw |  |
| F8 | hardware | Carried from the 0.11 list (runs of 2026-12-05 on Kite eefe965): 0.12 changes the link framing only (the leading delimiter, the idle gap after taking the TX line), not the radio code, and the 868 MHz band was in use by another experiment on this bench, so the check was not repeated. The 0.11 row: Carried from the 0.10 list (runs of 2026-11-29 on Kite da0d5c2): in the 0.11 runs the V3 stood next to the port and its carrier read -48 dBm against -78 dBm, as in the first 0.10 runs; the 0.11 firmware changes the link and the loader, not the radio code, and this check was not repeated at a level the check sets. 2 runs failed with the V3 next to the port, its carrier read at -37 and -55 dBm against -78 dBm (see above). Then two series of 3. In the first, 1 run failed in the watcher, not the port: the port's one frame (about 6 ms) reached the SDR only 19 dB above its floor, 1 dB over the watcher's threshold, and a dip of 0.1 ms split it into two bursts (4.0 and 1.7 ms), counted as two transmissions. With the SDR moved closer to the port (the frame 51 dB above the floor) the second series passed 3 of 3 | 5/8 |
| F9 | simulator | the reply is placed from the observed tx_done, which needs a lockstep simulator |  |
| F10 | hardware | Carried from the 0.11 list (runs of 2026-12-05 on Kite eefe965): 0.12 changes the link framing only (the leading delimiter, the idle gap after taking the TX line), not the radio code, and the 868 MHz band was in use by another experiment on this bench, so the check was not repeated. The 0.11 row: Carried from the 0.10 list (runs of 2026-11-29 on Kite da0d5c2): in the 0.11 runs the V3 stood next to the port and its carrier read -54 dBm against an upper edge of -66 dBm, as in the first 0.10 runs; the 0.11 firmware changes the link and the loader, not the radio code, and this check was not repeated at a level the check sets. 2 runs failed with the V3 next to the port, the carrier read at -39 and -55 dBm against an upper edge of -58 dBm (see above). Then two series of 3, before and after the SDR was moved, all passed. The reply bound (1100 µs) is judged on the host's clock through the link's allowance (slowest reply 15.1 ms), which a hardware run cannot separate from the port; it rests on the measurement on the co-processor's own clock (longest reply 859 µs), made for the 0.8 list and not repeated with the 0.10 firmware. | 6/8 |
| L1 | hardware | over the UART, where the loader serves the link: enter_loader, the loader's ready, hello, loader_exit |  |
| L2 | simulator | replaces the application with a test image that is not a program, which needs a simulated co-processor; passed on the simulator build of the same commit |  |
| L3 | simulator | replaces the application with a test image that is not a program, which needs a simulated co-processor; passed on the simulator build of the same commit |  |
| L4 | simulator | replaces the application with a test image that is not a program, which needs a simulated co-processor; passed on the simulator build of the same commit |  |
