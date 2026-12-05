# Bridle 0.11.0

Protocol 0.11. A host and a co-processor that speak 0.10 do not work with one that speaks 0.11: `ready` has a new
device cap and five new info ids, and the version has to match exactly (section 10.1 of the specification). Flash the
co-processor and update the host together. A loader (below) is the one exception: a host accepts it whatever its
minor.

What changed against 0.10.0:

- **A loader mode and firmware update messages.** A co-processor may carry a small permanent loader stage that takes a
  new application image over the link. A loader says so in its `ready`: `proto_major` 255, with `proto_minor` the
  revision of the loader protocol (1). Five messages take the new block 0x70 to 0x7F: the application's
  `enter_loader`, which reboots into the loader, and the loader's `fw_begin`, `fw_data`, `fw_end` and `loader_exit`. A
  loader answers `hello` and its four; everything else is `error(unknown_type)`. A loader starts by itself when no
  valid application is stored. Section 3.3 has the rules, section 8.7 a sequence.
- **An image header** a host reads without the co-processor: magic, header version, board, firmware version, protocol
  version, size, SHA-256 of the body and a reserved field for a signature. The reference package builds and reads it
  (`build_image`, `read_image`, `fw_data_chunks`).
- **A loader's `ready` has its own content.** After `cmd_seq`, `proto_major` 255 and `proto_minor` it holds only info
  entries, from `fw_version`, `board`, `reset_cause`, `app_valid`, `app_fw_version`, `app_proto` and `max_reply_ms`; it
  has no `mcu` and no `caps`. `max_reply_ms` (1 to 30000) is the loader's own reply limit, and a host waits that long
  for every reply. A loader refuses trailing bytes in any message with `malformed`. The application's `ready` is not
  frozen beyond its start.
- **Device cap `loader_entry`** (bit 3) says that the application takes `enter_loader`; info ids `app_valid`,
  `app_fw_version`, `app_proto` and `max_reply_ms` belong to a loader's `ready` and name the application it holds.
  Info `loader_link` (`0x0A`) belongs to an application with the cap: 1 when its loader serves the link that `ready`
  goes out on, 0 when it does not. On a link its loader does not serve, the application answers `enter_loader` with
  `error(unsupported)` naming the bit of `loader_entry` and reboots nothing, and the runner skips L1 to L4 and the
  loader scenarios there. ADR 0020. Error codes 13 to 18 are new: `wrong_board`,
  `bad_image`, `bad_hash`, `out_of_order`, `flash_fail`, `no_app`. An `error(out_of_order)` is four bytes longer than
  any other `error`: after `detail` it carries `expected_offset` (u32), the offset the loader expects next.
- **Section 10.3 lists the loader's part as never changing**, and `tools/check_spec.py` holds it.
- **Checks.** C11 (the application refuses the update messages), L1 (enter and leave the loader) and L2 to L4 (scenarios
  of a successful update, refused updates and an interrupted one) are new. The update scenarios replace the
  application with a test image that is not a program, so they run on a simulated co-processor only.
- **A vector changes.** `tx_io868_long_preamble` uses a `preamble_bytes` of 2448 (510 ms at 38.4 kb/s, the wake-up the
  hub of Home IO Control defaults to) instead of 2472; the wire format is the same.
- **The runner's reset stand-in has its own seq.** A scenario's `reset` step is sent as a `soft_reset` whose `ack` is
  not an event; its seq is one that no host step of the scenario uses, so the runner never drops a scenario's own `ack`
  with it (over a serial link `boot_handshake` otherwise fails whenever the two seqs meet).
- **ADR 0018** records that the loader is part of what never changes, **ADR 0019** that an image has a hash and no
  signature.

## Recordings

`bridle-session migrate` carries a 0.10 recording to 0.11: each `ready` reports 0.11 and is encoded again with its
CRC. A recording that holds a message of a type 0.11 defines in the loader's block (0x70 to 0x74) is refused, because
those bytes are a command in 0.11 that the recorded reply did not answer; the other types of the block stay undefined
and are carried over.

## What a port does

- A co-processor with a loader sets cap `loader_entry`, states `loader_link` in every `ready` for the link it goes
  out on, answers `enter_loader` (with a correct magic) with `ack` and reboots into the loader on a link its loader
  serves, and with `error(unsupported)` on one it does not. Without the cap it answers `error(unsupported)` naming the bit.
- A loader follows section 3.3: its own `ready` (no `mcu`, no `caps`, a `max_reply_ms` it keeps), strict in-order data, a repeated chunk acked again, a new
  `fw_begin` starting over, the application invalid from `fw_begin` until the hash matched.
- An application answers the four update messages with `error(unknown_type)`.
- A host reads the image header before it sends anything and refuses an image for another board.
- A host that reads an `error` reads `expected_offset` after `detail` when the code is `out_of_order`.

The generated C++ headers gain `is_loader_command()`, `IMAGE_HEADER_BYTES`, `FW_DATA_MAX_BYTES`, `LOADER_PROTO_MAJOR`,
`LOADER_REVISION` and the new vectors.

No port has passed the new checks yet, so there is no conformance list for 0.11.
