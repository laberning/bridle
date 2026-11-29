# Bridle 0.9.1

Protocol 0.9, as in 0.9.0: no byte on the wire changes and no behaviour changes. A host or a co-processor that speaks
0.9.0 works with one that speaks 0.9.1, and nothing has to be flashed again. The generated C++ headers differ from
those of 0.9.0 in comments only.

What changed:

- The specification is its own file, `SPECIFICATION.md`. `README.md` is a short first page: what Bridle is, who needs
  what from the repository, and what in the protocol is generic and what exists for io-homecontrol. Section numbers
  and anchors are those of 0.9.0, so a link to `README.md#<section>` becomes `SPECIFICATION.md#<section>`.
- Every type, field and enum value of `bridle.ksy` has a description. Each error code says what it means and what its
  `detail` holds, and each parameter and info key says what it is.
- The specification has generated tables for the receive abort reasons, the pulse shapes and the reset causes, and
  the chip table names each part.
- Every scenario of `scenarios.yaml` has a description, and the schema requires one.
- The wire guard and the names guard read an enum entry the same with and without a description.

## Renames of protocol 0.9

Unchanged from 0.9.0: what 0.9 renamed against 0.8.

**Messages**

| Before | Now |
|---|---|
| `frame_start` | `rx_start` |
| `rx` | `rx_frame` |

**Fields**

| Before | Now |
|---|---|
| `rx.t_us` | `rx_frame.t_sync_us` |
| `rx.crc` | `rx_frame.fcs` |
| `ready.chip_id` | `ready.mcu` |
| `tx.t_main_us` | `tx.t_main_start_us` |
| `strobe.len_template` | `strobe.len_frame_template` |
| `strobe.template` | `strobe.frame_template` |
| `radio_descriptor.max_payload` | `radio_descriptor.max_payload_bytes` |
| `radio_caps.scheduled_tx` | `radio_caps.at_time` |
| `event_mask.frame_start` | `event_mask.rx_start` |
| `event_mask.crc_error_rx` | `event_mask.rx_fcs_bad` |
| `stats.rx_crc_err` | `stats.rx_fcs_bad` |

**Enums**

| Before | Now |
|---|---|
| `chip_id` | `chip` |
| `crc_state` | `fcs_state` |
| `frame_stage` | `rx_stage` |

**Codes and ids**

| Before | Now |
|---|---|
| `param_id: rx_len` | `param_id: rx_capture_bytes` |
| `info_id: rx_queue_depth` | `info_id: event_queue_depth` |
| `rx_abort_reason: aborted_for_tx` | `rx_abort_reason: tx_started` |
| `error_code: busy` | `error_code: radio_busy` |
| `error_code: param_range` | `error_code: out_of_range` |
| `error_code: bad_length` | `error_code: malformed` |

**Profile keys in the `.ksy`**

| Before | Now |
|---|---|
| `-crc` | `-fcs` |
| `-turnaround-us` | `-then-rx-turnaround-us` |
| `-rx-start-us` | `-rx-on-latency-us` |
| `-tx-start-us` | `-tx-latency-us` |
| `-rssi-reply-us` | `-get-rssi-reply-us` |

**Profile constants in the generated header**

| Before | Now |
|---|---|
| `TURNAROUND_US` | `THEN_RX_TURNAROUND_US` |
| `RX_START_US` | `RX_ON_LATENCY_US` |
| `TX_START_US` | `TX_LATENCY_US` |
| `TX_START_CCA_US` | `TX_CCA_LATENCY_US` |
| `RSSI_REPLY_US` | `GET_RSSI_REPLY_US` |

**Release files**

| Before | Now |
|---|---|
| `bridle_enums.h` | `bridle_protocol.h` |

**Vectors**

| Before | Now |
|---|---|
| `tx_io_wake_strobe` | `tx_io2g4_wake_strobe` |
| `tx_io_short_wake_strobe` | `tx_io2g4_short_wake_strobe` |
| `rx_scan_io_idle` | `rx_scan_io2g4_idle` |
| `frame_start_sync` | `rx_start_sync` |
| `frame_start_preamble_868` | `rx_start_preamble_io868` |
| `rx_crc_ok` | `rx_frame_fcs_ok` |
| `rx_crc_bad` | `rx_frame_fcs_bad` |
| `rx_io868_raw` | `rx_frame_io868_raw` |
| `rx_abort_for_tx` | `rx_abort_tx_started` |
| `rx_abort_no_sync_868` | `rx_abort_no_sync_io868` |
| `error_bad_length` | `error_malformed` |
| `error_param_range_field` | `error_out_of_range_field` |

**Scenarios**

| Before | Now |
|---|---|
| `newer_rx_on_replaces_a_pending_retune` | `newer_rx_on_replaces_a_waiting_retune` |
| `rx_on_to_the_current_frequency_cancels_a_pending_retune` | `rx_on_to_the_current_frequency_cancels_a_waiting_retune` |

**Conformance checks**

| Before | Now |
|---|---|
| `C8` | `C2` |
| `C9` | `C3` |
| `C10` | `C4` |
| `C11` | `C5` |
| `C12` | `C6` |
| `C14` | `C7` |
| `C16` | `C8` |
| `C17` | `C9` |
| `C18` | `C10` |
| `C2` | `Q1` |
| `C3` | `Q2` |
| `C4` | `Q3` |
| `C5` | `Q4` |
| `C6` | `Q5` |
| `C7` | `Q6` |
| `C13` | `Q7` |
| `C15` | `Q8` |
| `C19` | `Q9` |
| `C20` | `Q10` |
