# Bridle 0.9.0

Protocol 0.9. Names and descriptions only: no byte on the wire changes and no behaviour changes. A host and a
co-processor still have to speak the same version (§10.1), so both move to 0.9 together.

What changed:

- Messages, fields, codes, profile keys and constants follow the naming rules of
  [ADR 0015](../docs/adr/0015-names-follow-a-few-rules.md). Every rename is in the tables below.
- The generated C++ header is `bridle_protocol.h` (`bridle gen-cpp-protocol`). It held more than enums before, too.
- The conformance checks are numbered by group: `C` for the common checks, `Q` for the 802.15.4 checks, `F` for
  `gfsk_raw`.
- A field of 0.8 was called `template`, a C++ keyword, so the C++ parser generated from the `.ksy` did not compile.
  It is `frame_template` now, and `make check` compiles the generated parser.
- The specification defines what it left open: every `stats` counter, the time each reception event carries, and the
  words device, port, message, link frame and frame.
- `bridle-session migrate` renames a 0.8 recording; every message keeps its bytes, except the version a `ready`
  reports.
- `tools/names_guard.py` (in `make check`) proves against `bridle-v0.8.0` that nothing but names differs
  ([ADR 0012](../docs/adr/0012-nothing-is-released-that-no-port-has-passed-a-check-for.md)).

## Renames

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
