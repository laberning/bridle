# Bridle 0.10.0

Protocol 0.10. A host and a co-processor that speak 0.9 do not work with one that speaks 0.10: the radio descriptor in
`ready` is two bytes longer, and the version has to match exactly (section 10.1 of the specification). Flash the
co-processor and update the host together.

What changed against 0.9.1:

- **A radio states the least gap of its strobe.** The radio descriptor ends with a new field, `strobe_min_gap_us`: the
  shortest gap between the end of one strobe frame and the start of the next that the radio keeps on time. A `tx`
  whose strobe period leaves less (period minus the frame's airtime) is answered `error(out_of_range)` naming `strobe`
  and nothing is sent, instead of a train whose slots come late and are skipped. With it the `strobe_jitter_us` of the
  descriptor holds for every period a radio accepts. 0 is no limit beyond the ramp-up, and is what a radio without
  radio cap `strobe` states. Section 5 has the rule, `error_out_of_range_strobe_gap` is its vector, check C9 tests the
  refusal and check Q4 a short train at exactly the gap. The runner's reference radio keeps its own gap when it sends a
  carrier or a train, and skips a check that would need less.
- **A host without a reset line.** Section 2.1 says that the reset line of the UART binding is optional and what a
  host without it cannot do (restart a co-processor that has hung). Section 8.1 has a second boot sequence for it: the
  host sends `hello` after its own start and repeats it until a `ready` answers. Section 7 agrees. Nothing changes on
  the wire.
- **A scenario that can fail.** In `commands_during_a_transmission_are_acked_at_once_and_applied_after_it` the frame
  after the `idle` is on 2450 MHz, the frequency of the `tx`, where a radio that applied the `tx`'s `then_rx` instead
  of the `idle` would receive it. Before, it was on 2475 MHz, where neither would. The reference stand-in has a bug,
  `tx-ignores-idle`, which the scenario now fails.
- **ADR 0016** records that the link framing stays without a length field. **ADR 0017** lets a check's repeated series
  be carried to a later release under conditions its text names; this release carries none.
- The `.ksy` no longer says `-names-only`: 0.10 is not a renaming release.

## Recordings

`bridle-session migrate` carries a 0.9 recording to 0.10: each radio descriptor, in the header and in every `ready`,
gets `strobe_min_gap_us` 0, which says exactly what a 0.9 co-processor told its host (the ramp-up was the only limit),
and each `ready` reports 0.10 and is encoded again with its CRC. A recording of an older protocol is read in its own
names and with the longer descriptor by `bridle-session validate`, and migrates through every step.

## What a port does

- A co-processor sets `strobe_min_gap_us` to the least gap its strobe keeps, and refuses a `tx` that leaves less.
- A host that sends a strobe with a period shorter than the radio's airtime plus `strobe_min_gap_us` gets
  `out_of_range` naming `strobe`. The io-homecontrol wake-up trains of the specification leave 648 µs.

The generated C++ headers change with the descriptor (`RADIO_DESCRIPTOR_BYTES`, the protocol minor) and with the new
vector `error_out_of_range_strobe_gap`.
