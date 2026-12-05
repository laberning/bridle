# ADR 0018: The loader is part of what never changes

**Status:** Accepted, amended by [ADR 0020](0020-an-application-refuses-to-enter-a-loader-that-does-not-serve-its-link.md) (an application refuses `enter_loader` on a link its loader does not serve)

## Context

A host can only talk to a co-processor whose protocol version it accepts, and while the major is 0 that means the
same minor (section 10.1). A co-processor that needs a new firmware is often exactly one whose version the host
refuses, so the update could not use the protocol that the firmware speaks. Replacing the firmware over USB works for
a board on the desk, not for one built into a device.

## Decision

- **A co-processor may carry a small permanent loader stage** that is never rewritten. The loader speaks only the
  part of the protocol that never changes (section 10.3) and the update messages.
- **A loader says so in the bytes that are frozen:** its `ready` carries `proto_major` 255, and `proto_minor` is the
  revision of the loader protocol (1). A host of any version reads that, and accepts a loader whatever the minor of
  its own protocol is. A host that does not know loaders refuses it as an unknown version.
- **Five messages, in the block 0x70 to 0x7F that is reserved for the loader:** `enter_loader` (application, gated by
  the device cap `loader_entry`), `fw_begin`, `fw_data`, `fw_end` and `loader_exit`. A loader answers `hello` and
  the last four, every other type with `error(unknown_type)`, `enter_loader` included; an application answers those
  four with `error(unknown_type)` too.
- **An image has a fixed header a host reads without the co-processor** (magic, header version, board, firmware
  version, protocol version, size, SHA-256, a reserved field), so a host refuses an image for another board before it
  sends a byte.
- **An update restarts, it never resumes.** `fw_begin` makes the stored application invalid before anything is
  written, so an interrupted update always ends in the loader. A host that lost a reply or the power starts again
  with `fw_begin`. A chunk that repeats the last one is acked again without being written.
- **A loader's `ready` has its own content after the marker.** It holds `cmd_seq`, `proto_major` 255 and `proto_minor`,
  then only info entries from the loader's own set: `fw_version`, `board`, `reset_cause`, `app_valid`,
  `app_fw_version`, `app_proto` and `max_reply_ms`. It has no `mcu` and no `caps`. The marker decides how the rest of
  the body is read. `error` is shared with the application and was frozen already.
- **The loader states its own reply limit.** `max_reply_ms` (1 to 30000) in its `ready` is the longest it takes to
  answer any command, and a host waits that long for every reply. The specification fixes the upper cap, not one
  figure for every port, because the flash decides how long an erase takes. A loader should erase page by page as the
  data arrives, so that `fw_begin` only invalidates the stored application.
- **A loader refuses trailing bytes in any message with `malformed`**, a longer header of a later header version
  included, whatever the version rule of section 2.2 says for a released protocol.
- **What is frozen** (section 10.3, held by `tools/check_spec.py`): the marker, the loader's `ready` as above with the
  info TLV frame, the five messages and who answers them, `ack`, `error` and the new error codes, the image header, the
  reply limit and the refusal of trailing bytes. **The application's `ready` is not frozen** beyond its start
  (`cmd_seq`, `proto_major`, `proto_minor`): its `mcu`, `caps` and the rest may change.

## Consequences

- A host can update a co-processor of any protocol version, and can show "no valid firmware" from the loader's
  `ready` without sending anything.
- The frozen part grows. Anything in it can never change in a later release, so a resume rule, a signature scheme or
  a second hash is not added later: it is a new message with its own type, or a new loader revision.
- The application keeps its freedom: nothing of its `ready` after `proto_minor` is frozen by the loader. The loader's
  own `ready` can only grow by new info ids. `error` is shared, so its layout stays frozen for both.
- A port with a loader needs one more image on the board, and the application gets one more command.
- Conformance checks C11 and L1 to L4 hold a port to the rules (ADR 0012); the update scenarios run on the simulator
  only, because they replace the application with a test image that is not a program.
