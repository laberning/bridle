# ADR 0004: The `.ksy` is the single source

**Status:** Accepted

## Context

A binary protocol needs three things specified: the byte layout of every message, examples that two
implementations must reproduce byte for byte, and the behaviour that no layout expresses (ordering,
timing, liveness, versioning). Codes that each implementation writes down by hand drift: a field inserted into a command would renumber
a hand-written field index in one implementation and not in another.

## Options considered

| Option | Verdict |
|---|---|
| Protocol Buffers with nanopb | Changes the wire format to varint TLVs, adds a runtime library to every co-processor port, and still needs prose for behaviour. Rejected. |
| CBOR with CDDL | Same wire-format change; CDDL tooling is thin for C on microcontrollers. Rejected. |
| AsyncAPI | Describes message-driven APIs over brokers and sockets; has no standard way to express binary field layouts. Rejected. |
| JSON Schema alone | Describes a data model, not bytes. Used only to validate the example files. |
| Prose tables only | Not machine-checkable, and drifts between implementations. Rejected. |
| CommsDSL with COMMS | Generates header-only C++ for bare-metal targets, but XML is harder to read than YAML, it puts a template-heavy library into every firmware, and its Python story is SWIG bindings. Not adopted. |
| ASN.1 with ACN and `asn1scc` | Technically strong, but a niche notation for contributors, a .NET toolchain and weak Python support; it would replace Kaitai entirely. Not adopted. |
| bitproto, zserio | Serialization formats with their own wire layout; they cannot describe this protocol's bytes. Rejected. |

## Decision

- **Byte layout: a [Kaitai Struct](https://kaitai.io) `.ksy`** (`bridle.ksy`). It is declarative and
  made for this: fixed little-endian fields, bit flags, enums, conditional fields, length-prefixed
  arrays, TLV switches. It covers the decoded message (`msg_type · seq · body · crc`); the COBS framing
  and the CRC value are covered by the vectors.
- **The `.ksy` is the single source of every code**: message types, params, info ids, profiles,
  capabilities, error codes and the other enums, and the protocol version (`-protocol-version`). The
  tables in the specification are rendered from it. The reference codec, the C++ headers and the checker read
  it as data; none restates a code by hand, and the checker fails on a hand-written table.
- **Examples: `vectors.yaml`** with a JSON Schema written in YAML. Message ↔ byte pairs, positive and
  negative, which every codec must reproduce. The reference codec generates them.
- **Behaviour: normative prose** (`SPECIFICATION.md`), **behaviour scenarios** (`scenarios.yaml` with a
  schema), an **executable conformance runner** and a **session linter** that tests any recorded trace
  against the invariants a trace can show.
- **The Kaitai compiler is pinned and only checks.** The Java release (0.11) generates a read-write
  Python parser, and `tools/check_spec.py` proves the `.ksy`, vectors, scenarios, schemas, reference
  codec and specification tables agree. Nothing runs Kaitai code at runtime, and the `.ksy` uses only
  long-stable features, so even a stalled Kaitai leaves a readable specification.
- **C++ codecs stay hand-written and small.** Kaitai's C++ target is parse-only and uses exceptions and
  heap allocation. A host and a firmware keep codecs proven against the vectors and the scenarios;
  what is generated for them is the code tables, the field indices, the vectors and the scenarios
  (`bridle_protocol.h`, `bridle_vectors.h`, `bridle_scenarios.h`).

## Consequences

- Changing a code means editing the `.ksy` and regenerating; a hand edit of a generated table or of a
  code in a tool fails `make check`.
- The check needs Java and Graphviz for the site, so it runs here and in this repository's CI, never in
  a consumer's build.
- A generator of C++ codecs from the `.ksy` stays possible later; it pays off only if the message set
  keeps changing after 1.0 or a third implementation appears.
