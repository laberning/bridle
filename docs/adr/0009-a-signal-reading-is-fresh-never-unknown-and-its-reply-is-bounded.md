# ADR 0009: A signal reading is fresh, never unknown, and its reply is bounded

**Status:** Accepted

## Context

`get_rssi` returned "the level" of a receiving radio and promised nothing about when the level was taken. Two ports
differed. One waited for its receiver to start and then sampled, so every reading was fresh. The other answered from a
value it refreshed in the background, and with a fixed level near the bottom of the range while no reading existed, after
a retune or after a send. That level was not marked as "unknown" on the wire, so a host that treated it as "no reading"
counted it as a quiet channel, and one that did not counted it as a real, very quiet reading. Either way a clear-channel
check of an io-homecontrol host (a series of readings about 1 ms apart,
[ADR 0096](https://github.com/laberning/home_io_control/blob/main/docs/adr/0096-the-hubs-requests-take-a-free-channel-and-are-never-forced-onto-a-busy-one.md)
of Home IO Control) could pass on a channel that carried a transmission, which only a co-processor's own `tx.cca` right
before the send would have caught. The
defect was not limited to the moments after a retune: a cached level is stale on a channel listened on for a long time
as well.

A series of readings a millisecond apart also needs the replies to come promptly, and a host must be able to rely on
that for any co-processor. A reply whose time is whatever the port happens to need is a timing a host cannot plan with.

## Options considered

- **Keep the reading unspecified and let each port document its settle time.** The host would carry one figure per
  firmware, which is what a protocol is meant to remove. The cached level would stay legal.
- **A level that means "unknown".** A reserved value (or a flag in the reply) saying that no reading exists. Every host then
  needs a rule for what to do with it, and a reading that is available but late is easier to give than a reply that says
  "ask again". A radio that cannot take a reading at all has `radio_fault`.
- **A cache with a stated maximum age.** The age is another per-port figure, and a reading 1 ms old is the wrong answer
  to a check that asks whether a carrier is on the air now.
- **One command that measures for a given time and reports the highest level** (`measure for this long`). It would save
  UART round trips, but both checks a host needs are readings spaced in time, which `get_rssi` already expresses once its
  reading is fresh. The host's rule for when a channel counts as free lives in the host, and a host would not use the new
  command. A feature no host uses is what [ADR 0012](0012-nothing-is-released-that-no-port-has-passed-a-check-for.md) keeps
  out of a release.

## Decision

- **The reading is taken after the command arrives**, on the frequency the radio receives on, with the receiver
  listening, and never from a value measured earlier: not from a cache, not from the previous frequency or state. The
  co-processor holds the reply until then. This holds right after a retune, right after a transmission and on a channel
  listened on for a long time alike, on every profile.
- **A reading behind a command that waits is refused.** One rule in SPECIFICATION.md §2.2 covers every command that waits behind a
  frame in progress or a transmission (today an `rx_on` that retunes and an `rx_scan` behind a frame, and an `rx_on`,
  `rx_scan` or `idle` during a transmission): until it takes effect the radio is not in the state the host asked for,
  and a later `rx_on`, `rx_scan`, `idle` or `tx` replaces it unless it is refused (a `tx` answered `channel_busy` has
  begun and replaces it, [ADR 0010](0010-a-refused-command-changes-nothing.md)). `get_rssi` is answered `error(radio_busy)` at once (the definition of
  `radio_busy` is widened), instead of being held for as long as the frame lasts, which on `gfsk_raw` can be a second or more. The
  scenarios `get_rssi_behind_a_waiting_retune_is_busy` and `get_rssi_behind_a_waiting_scan_is_busy` and their `gfsk_` counterparts
  check it.
- **No value stands for "unknown".** `rssi_dbm` is a measurement. A radio that cannot take a reading answers
  `error(radio_fault)`.
- **Each profile states a `get_rssi` reply bound**, in the table of SPECIFICATION.md §4: the time from the arrival of the command's
  last byte at the co-processor to the first byte of the reply being queued. The transit over the link and the host's
  processing are outside it. It is measured on the co-processor's own clock, on every port of the profile, and covers the
  wait for a receiver that is starting. The bound has no exception.
- **A conformance check holds a port to it** (Q10 for 802.15.4, F10 for `gfsk_raw`; the external transmitter of SPECIFICATION.md §11,
  `--ref-cmd`, supplies the carrier where the reference radio cannot send one): with the reference radio sending a
  carrier on the frequency from the moment the command arrives, a reading right after a retune, right after a send and on a
  channel listened on for a long time must all see it, and each reply must come within the bound. A further case holds
  a forced `rx_on` to it: with the radio in a reception on the carrier (a frame, or on `gfsk_raw` a preamble that waits
  for its sync word), a forced retune is reported as `rx_abort(forced_retune)` and the `get_rssi` behind it is
  answered within the bound, not `radio_busy`. The runner tells from the radio's events whether a reception was in progress
  when the retune came; a port that cut one without that abort fails at once, and only an attempt that found none is
  taken again, up to 5 times. On the reference radio's carrier, a strobe of 32-byte frames, a frame is 40 bytes on the
  air (5 of SHR, 1 of PHR, 32 of PSDU, 2 of FCS) at 32 µs each, 1280 µs, in a period of 1340 µs (60 µs of ramp). A
  reception is in progress from the end of the SFD, 160 µs into the frame, to its last bit: 1120 µs of each period. A
  command at a random instant finds none in 220 / 1340 = 16.4 % of attempts. The instant is random by construction: the
  runner waits a seeded random delay of up to one strobe period (the seed that Q7 uses for its random phase) between the
  radio's report of the carrier and the forced `rx_on`, so the attempts are independent of each other and of the
  carrier's phase, and a correct port fails 5 such attempts in a row in 0.164^5 = 1.2e-4 of runs (3 attempts would be
  4.4e-3). The result line lists these attempts, so a series of runs shows the observed share next to the derived one.
  Where the forced part cannot be judged (an external carrier that gives an 802.15.4 radio no `rx_start`), the check
  is skipped with the reason and says which other parts were observed and held: a part not judged is not passed (ADR
  0012). Five attempts without a reception in progress fail the check. A figure that is not
  stated is a placeholder (`pending`) that the checker accepts and the release build refuses (ADR 0012).
- **The bounds of 0.8** are 650 µs for `ieee802154_oqpsk_250k` and 1100 µs for `gfsk_raw`. Each is the largest
  reading time measured over all runs on the final images, plus 25 %, rounded up to the next 50 µs: 508 µs x 1.25 = 635
  µs gives 650 µs, and 859 µs x 1.25 = 1073.75 µs gives 1100 µs. The measuring build of one port logged, after each
  reading it answered, the time from the main-loop pass before the command to the reply being queued, on the port's own
  clock. That span contains the one the bound defines (the command's last byte in to the reply's first byte queued)
  and so bounds it from above; the host's clock and the link are in none of it. It ran on two nRF52840 boards
  (802.15.4) and on one nRF52840 board with an SX1262 (`gfsk_raw` at 868 MHz), 500 readings per case, board and profile
  in four cases: right after a retune (the command in the same write as the `rx_on`), right after a transmission (a
  `get_rssi` timed to land just after its end, and asked again at once after a `radio_busy`), on a channel listened on for 500
  ms, and during an `rx_scan` with the shortest dwell. Correctness runs of 200 readings per case with the reference
  radio's carrier (settled, retune, send, retune-delay pairs) on the two 802.15.4 boards, with the same build, reached
  508 µs (board A, send) and 480 µs (board B); these are the larger 802.15.4 figures. Median / 99th percentile / maximum
  in µs:

  | Board and profile | Retune | Send | Long | Scan |
  |---|---|---|---|---|
  | A, 802.15.4 | 441 / 446 / 447 | 196 / 437 / 439 | 196 / 201 / 201 | 217 / 268 / 324 |
  | B, 802.15.4 | 458 / 463 / 465 | 207 / 401 / 452 | 207 / 212 / 212 | 227 / 285 / 303 |
  | B, `gfsk_raw` | 857 / 859 / 859 | 273 / 720 / 722 | 270 / 275 / 275 | 808 / 832 / 834 |

  A port is held to the bound, not to these figures.
- **A co-processor firmware's own settle figures stay inside the firmware.** A host carries none of them.

## Consequences

- A host can build any channel check from readings, whatever co-processor it talks to, and a missing reading never has to
  be judged.
- A port that answered from a cache or with a level that meant "no reading" has to change, which is allowed in a 0.y
  version; a port that already waited for its receiver passes unchanged.
- The bound is a figure per profile in the specification and in the generated headers (`GET_RSSI_REPLY_US`, present when it is
  stated), so a host's reply timeout is the bound plus its own transit, not a per-firmware constant.
- A host reading during an `rx_scan` gets the level of the frequency the scan is on at that moment, and `rssi` does not name
  it, so the host cannot attribute the reading to a channel and does not use it as the level of one; a host that needs a
  given frequency sends `rx_on` first. A dwell shorter than a reading takes may be extended once per requested reading,
  by no more than the reading needs, and the reply stays within the bound (SPECIFICATION.md §3.1, `rx_scan` details); otherwise the
  shortest allowed dwell would keep a reading from ever being fresh. The scenario `gfsk_get_rssi_during_the_shortest_scan_dwell`
  and its 802.15.4 counterpart check it, with two frequencies so that a hop falls due during a reading that outlasts the
  dwell. A hop to the frequency the radio is already on does not restart the receiver (SPECIFICATION.md §3.1), which the
  scenarios `scan_on_one_frequency_keeps_a_frame_in_progress` and `gfsk_scan_on_one_frequency_keeps_a_frame_in_progress`
  check. Q10 and F10 check that a reading during a scan over one frequency is still fresh.
- The reading rule of Q10 and F10: the first of five readings, 40 ms apart, and at least four of the five are at or above
  the window's lower edge; the upper edge is judged on the median of the five; the quiet-channel check is judged on the
  median of five quiet readings. The rule is stated once, in the criterion of Q10 (F10 says "as Q10"), and in
  `RSSI_LATER_READINGS_BELOW_ALLOWED` and `lower_edge_fault()` of the runner. The first reading is taken right after the
  event under test, so a stale or cached level shows there; a port whose later readings go stale has four below the
  edge and fails.
- **Why one reading of five may fall below the lower edge.** The reference radio's carrier is a strobe of 32-byte
  frames, one every 1340 µs, with a gap of about 60 µs between two frames (its transmitter ramps up), and a reading that
  lands in a gap reads the quiet level however fresh it is. Measured on a bench, with readings taken right after a
  retune against this carrier: 15 of 400 readings were below the lower edge (8 of 200 on one nRF52840 port, 7 of 200
  on another), a share of about 4 %. The readings are 40 ms apart, far more than a frame, so they are taken as
  independent. With that share, q = 15/400, an attempt of a correct port fails when its first reading is in a gap
  (q, 3.75 %) or two or more of its four later ones are (0.8 %): 4.5 % per attempt. A case takes up to three
  attempts, so a correct port fails a case about once in 10 000 (0.045^3 = 9 x 10^-5) and a check of four cases about
  4 times in 10 000. "Every reading" would have failed an attempt 17 % of the time (1 - (1 - q)^5), a case 0.5 % of the
  time and a check of four cases 2 % of the time. A port whose later readings go stale fails every attempt of
  every case, and a port that answers from a cache fails the first reading of every attempt.
- **The tolerance is a property of the reference carrier.** The share of 4 % is that of a strobe with a 60 µs gap every
  1340 µs, not of any carrier. A conformance run whose carrier comes from elsewhere, for example an external
  transmitter behind `--ref-cmd`, shows the tolerance is justified only by measuring it: take 400 readings of a port
  known to be correct, each 40 ms apart and the first of each series right after a retune as in the first case of Q10,
  against that carrier, and count those below the lower edge. The tolerance holds for that carrier if the count is at
  most 24. The limit is the 99th percentile of the binomial distribution of 400 readings at the reference carrier's
  gap share, q = 15/400, which was measured as the 8 of 200 and 7 of 200 readings below the lower edge right after a
  retune, on two nRF52840 ports against the reference carrier: 24 is the smallest count whose probability of being
  exceeded is at most 1 % (P(count at most 24) = 0.990, at most 23 = 0.983). It is not the reference's own 15: a count
  of 400 readings scatters around its share, and a carrier whose share equals the reference's would count more than
  15 in 43 of 100 measurements. A carrier with that share counts at most 24 in 99 of 100, while one with twice the
  share (7.5 %) passes the measurement in 15 of 100. If the reference carrier changes, its share is measured again the
  same way and the limit derived again by the same method. A carrier at the limit, 6 %, would let a
  correct port fail a case about 5 times in 10 000 (0.079^3) and a check of four cases about 2 times in 1 000, still a
  tenth of what "every reading" costs with the reference carrier. With a larger count the carrier needs fewer or
  shorter gaps before the run is a conformance result; the rule is not loosened for it.
- **Retries are reported.** A case of Q10 and F10 whose readings break the lower-edge rule is taken again, up to the air
  driver's attempts (3 for the reference radio and for `--ref-cmd`), and the result line says for each case how many
  attempts it took and why each earlier one failed (`case <name>: <n> attempts (attempt 1: <why>; ...)`), so a run that
  needed retries is visible, and a carrier that needs many of them is noticed. A retry is not a failure. Q8 and F8
  retry the same way, with one report from the same code, when the port transmits into the carrier instead of
  refusing with `error(channel_busy)`, because the carrier's gaps may let a clear-channel check find the channel
  clear.
- **The runner does not say where in the carrier a port transmitted.** The clause of an earlier attempt of Q8 and F8
  says that the port transmitted, and that the runner cannot tell whether its clear-channel check fell in a gap
  between the carrier's frames or on a frame. What decides is the instant the port sampled the channel, and the port
  does not report it: it lies before the start of the transmission by the port's own measurement window and
  turnaround, which the runner does not know and which, at 128 µs for an 802.15.4 energy detection (8 symbol periods
  in IEEE 802.15.4), is longer than the gap of about 60 µs. The start itself does not help either: `t_main_start_us` may be
  the port's calibrated estimate and no check holds it to the air (SPECIFICATION.md §3.2), and the two boards' clocks are tied
  only by a calibration frame at the start of the check and part from then on at a rate no part of this specification
  bounds. With a simulator the clocks are one clock and the carrier has no gaps, so the clause says that the port
  transmitted into the carrier.
- A host that meets `radio_busy` behind a waiting command asks again once the frame or transmission is over.
