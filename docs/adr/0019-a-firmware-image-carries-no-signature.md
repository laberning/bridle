# ADR 0019: A firmware image carries no signature

**Status:** Accepted

## Context

The loader of [ADR 0018](0018-the-loader-is-part-of-what-never-changes.md) writes an image it
receives over the link into the place of the application and then starts it. The image can be damaged on the way, or
the transfer can end early; it can also come from someone who should not be able to flash the board.

## Decision

- **The image header carries the SHA-256 of the body.** The loader computes the hash of what it wrote when `fw_end`
  arrives, and marks the application valid only when it matches (`error(bad_hash)` otherwise, with no valid
  application left). A damaged or incomplete image never starts.
- **There is no signature.** The link is a wire between two boards that the user owns, and whoever can drive it can
  also flash the board over USB. A signature would need a key to be kept and rotated for no protection that the board
  does not already lack.
- **A header field stays free for one** (reserved, zero), so a later loader revision can require a signature without
  changing the header's size or the offsets of the other fields.

## Consequences

- The hash protects against damage and mistakes, not against an attacker on the link.
- A host that must not accept foreign images checks the image's origin itself (for example against the published
  release sums) before it sends the image.
- Adding a signature later is a new loader revision that uses the reserved field; a loader of revision 1 keeps
  accepting images with the field zero.
