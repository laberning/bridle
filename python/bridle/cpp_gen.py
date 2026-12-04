"""C++ headers generated from the spec package, for every C++ implementation of Bridle.

Two headers, both generated at build time and never committed (the .ksy and vectors.yaml are the
sources):

- ``protocol_header()``: every .ksy enum as an ``enum class``, the bits of every group of one-bit
  fields as mask constants, ``PROTO_MAJOR`` / ``PROTO_MINOR``, the message-direction functions
  (``is_command``, ``is_reply``, ``is_event``, ``is_known_command``), the reply each command draws,
  every command field's index (``field::<command>::<FIELD>``, the ``out_of_range`` detail), each
  profile's turnaround bound, standard preamble and, once measured, `get_rssi` reply bound, and the fixed body size of every reply and
  event. A codec takes its codes from here instead of copying a table.
- ``vectors_header()``: every vector of vectors.yaml as a ``constexpr`` table (name, direction,
  validity, message type, seq, decoded bytes, wire bytes, reject reason), so a codec's unit tests
  run against the same bytes as every other implementation.
- ``sessions_header()``: recorded sessions (bridle-session recordings) as ``constexpr`` tables of
  messages with their direction, host time and bytes, so a host's playback tests replay a real
  conversation without a YAML parser.
- ``scenarios_header()``: the co-processor's side of every 802.15.4 scenario of scenarios.yaml, as
  fully encoded messages in the order the scenario lists them, each with the time it is due and
  the host step it answers, so a driver's tests see the spec's own examples of legal orderings.

The output is deterministic (no timestamps, no host paths), valid C++17, and depends only on the
standard library and PyYAML, like bridle.py, so any build script can run it. Driven by ``bridle gen-cpp-protocol`` / ``gen-cpp-vectors`` /
``gen-cpp-scenarios`` and ``bridle-session gen-cpp``.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from . import bridle

DEFAULT_NAMESPACE = "bridle"
_KSY_NAME = bridle.KSY_PATH.name
_BANNER = "// GENERATED from {source} by bridle {command} -- DO NOT EDIT.\n"
_UINT_OF_KSY = {"u1": "uint8_t", "u2": "uint16_t", "u4": "uint32_t"}


def _camel(name: str) -> str:
    return "".join(part.capitalize() for part in name.split("_"))


def _comment(text: str) -> str:
    """One line of plain text for a `///` comment: Markdown emphasis and line breaks removed."""
    return " ".join(text.replace("**", "").split())


def _open_namespace(namespace: str) -> list[str]:
    if not re.fullmatch(r"[A-Za-z_]\w*(::[A-Za-z_]\w*)*", namespace):
        raise ValueError(f"not a C++ namespace: {namespace!r}")
    return [f"namespace {namespace} {{", ""]


def _enum_storage(enum: str) -> str:
    """The unsigned type the .ksy stores an enum in, taken from the fields that use it."""
    widths = {field["type"] for t in [bridle.KSY] + list(bridle.KSY["types"].values())
              for field in t.get("seq", []) if field.get("enum") == enum}
    if len(widths) > 1:
        raise ValueError(f"enum {enum} is stored in more than one width: {sorted(widths)}")
    if widths:
        return _UINT_OF_KSY[widths.pop()]
    top = max(bridle._enum_entries(enum))
    return "uint8_t" if top <= 0xFF else "uint16_t"


def _bit_groups() -> list[tuple[str, int, list[tuple[str, int, str]]]]:
    """(name, width in bits, [(field, bit, doc)]) for every type's run of bit fields.

    A type made only of bit fields (a flags type such as `device_caps`) gives its own name; a
    message with a flags byte among other fields (`tx`, `rx_on`) gives `<type>_flags`.
    """
    groups = []
    for type_name, t in bridle.KSY["types"].items():
        seq = t.get("seq", [])
        run = [f for f in seq if re.fullmatch(r"b\d+", str(f.get("type", "")))]
        if not run:
            continue
        indices = [seq.index(f) for f in run]
        if indices != list(range(indices[0], indices[0] + len(run))):
            raise ValueError(f"type {type_name} has more than one run of bit fields")
        width = sum(int(f["type"][1:]) for f in run)
        if width not in (8, 16, 32):
            raise ValueError(f"type {type_name}: bit fields span {width} bits, not a whole u1/u2/u4")
        bits, position = [], 0
        for field in run:
            size = int(field["type"][1:])
            if not bridle.is_reserved(field["id"]):
                if size != 1:
                    raise ValueError(f"{type_name}.{field['id']}: only one-bit fields get a mask")
                bits.append((field["id"], position, field.get("doc", "")))
            position += size
        name = type_name if len(run) == len(seq) else f"{type_name}_flags"
        groups.append((name, width, bits))
    return groups


_KSY_FIXED_BYTES = {"u1": 1, "u2": 2, "u4": 4, "s1": 1, "s2": 2}


def _fixed_body_bytes(type_name: str) -> int:
    """The bytes of a body type that are always there: its fixed-width fields, bit-fields packed into
    whole bytes; a conditional, repeated, nested or length-prefixed field adds nothing."""
    total, bits = 0, 0
    for field in bridle.KSY["types"][type_name]["seq"]:
        kind = str(field.get("type", ""))
        if "if" in field or "repeat" in field or "size" in field or field.get("size-eos"):
            continue
        if re.fullmatch(r"b\d+", kind):
            bits += int(kind[1:])
        elif kind in _KSY_FIXED_BYTES:
            total += _KSY_FIXED_BYTES[kind]
        elif kind in bridle.KSY["types"]:
            total += _fixed_body_bytes(kind)
    return total + bits // 8


def _direction_functions() -> list[str]:
    (cmd_lo, cmd_hi), (rep_lo, rep_hi), (evt_lo, evt_hi) = (bridle.RANGES[k] for k in ("command", "reply", "event"))
    known = sorted(v for v in bridle.MSG_TYPE.values() if bridle.is_known_command(v))
    loader = sorted(v for v in bridle.MSG_TYPE.values() if bridle.is_loader_command(v))
    out = ["/// The largest decoded message: msg_type, seq, body and CRC.",
           f"static constexpr size_t MAX_DECODED_BYTES = {bridle.MAX_DECODED};", "",
           f"/// A command: host to co-processor (0x{cmd_lo:02X}-0x{cmd_hi:02X}).",
           f"constexpr bool is_command(uint8_t type) {{ return type >= 0x{cmd_lo:02X} && type <= 0x{cmd_hi:02X}; }}",
           f"/// A reply (0x{rep_lo:02X}-0x{rep_hi:02X}): its body starts with `cmd_seq`.",
           f"constexpr bool is_reply(uint8_t type) {{ return type >= 0x{rep_lo:02X} && type <= 0x{rep_hi:02X}; }}",
           f"/// An event (0x{evt_lo:02X}-0x{evt_hi:02X}): no `cmd_seq`.",
           (f"constexpr bool is_event(uint8_t type) {{ return type >= 0x{evt_lo:02X}; }}" if evt_hi == 0xFF else
            f"constexpr bool is_event(uint8_t type) {{ return type >= 0x{evt_lo:02X} && type <= 0x{evt_hi:02X}; }}"),
           "/// Command types the spec retired: never reused, answered `unknown_type` like any undefined one.",
           "static constexpr uint8_t RETIRED_MSG_TYPES[] = {"
           + ", ".join(f"0x{v:02X}" for v in sorted(bridle.RETIRED_MSG_TYPES)) + "};",
           "/// A defined, non-retired command; anything else in the command range is `unknown_type`.",
           "constexpr bool is_known_command(uint8_t type) {",
           "  switch (type) {"]
    out += [f"    case 0x{v:02X}:" for v in known]
    out += ["      return true;", "    default:", "      return false;", "  }", "}",
            "/// A command a loader answers (`hello` and the update messages); anything else in the command range is",
            "/// `unknown_type` there (SPECIFICATION.md section 3.3).",
            "constexpr bool is_loader_command(uint8_t type) {", "  switch (type) {"]
    out += [f"    case 0x{v:02X}:" for v in loader]
    out += ["      return true;", "    default:", "      return false;", "  }", "}", "",
            "/// The specific reply a command draws besides `error`; 0 for a type that is not a command.",
            "constexpr uint8_t reply_type_of(uint8_t command) {", "  switch (command) {"]
    for value, entry in sorted(bridle._enum_entries("msg_type").items()):
        if "-replies" in entry:
            (reply,) = entry["-replies"]
            out += [f"    case 0x{value:02X}:  // {entry['id']}", f"      return 0x{bridle.MSG_TYPE[reply]:02X};"]
    out += ["    default:", "      return 0;", "  }", "}", ""]
    return out


def _field_indices() -> list[str]:
    out = ["/// Index of each command field in its .ksy `seq` (0-based, every entry counted): the",
           "/// `out_of_range` detail for a command other than set_params (SPECIFICATION.md section 2.2).",
           "namespace field {"]
    for value, entry in sorted(bridle._enum_entries("msg_type").items()):
        type_name = bridle.body_types().get(entry["id"])
        if not bridle.is_command(value) or type_name is None or type_name == "set_params":
            continue
        fields = [(i, f["id"]) for i, f in enumerate(bridle.KSY["types"][type_name]["seq"]) if f["id"] != "reserved"]
        if not fields:
            continue
        out.append(f"namespace {entry['id']} {{")
        out += [f"static constexpr uint8_t {name.upper()} = {i};" for i, name in fields]
        out.append(f"}}  // namespace {entry['id']}")
    return out + ["}  // namespace field", ""]


def _profile_constants() -> list[str]:
    out = []
    for _, entry in sorted(bridle._enum_entries("phy_profile").items()):
        name, pre = entry["id"], entry["-preamble"]
        bound = bridle.rssi_reply_bound_us(entry)
        # No constant while the bound is still `pending`: a port that uses it does not compile until it is set.
        reply = [] if bound is None else [
            f"static constexpr uint32_t GET_RSSI_REPLY_US = {bound};  ///< `get_rssi`: command's last byte in to reply queued"]
        out += [f"/// What every radio with profile `{name}` does (the .ksy keys `-then-rx-turnaround-us`, `-preamble`).",
                f"namespace profile_{name} {{",
                f"static constexpr uint32_t THEN_RX_TURNAROUND_US = {entry['-then-rx-turnaround-us']};  ///< `then_rx` bound",
                f"static constexpr uint32_t RX_ON_LATENCY_US = {entry['-rx-on-latency-us']};  ///< `rx_on` to listening",
                f"static constexpr uint32_t TX_LATENCY_US = {entry['-tx-latency-us']['plain']};  ///< `tx` to main frame",
                f"static constexpr uint32_t TX_CCA_LATENCY_US = {entry['-tx-latency-us']['cca']};  ///< `tx` with `cca`",
                *reply,
                f"static constexpr uint16_t STANDARD_PREAMBLE_BYTES = {pre['standard_bytes']};",
                f"static constexpr bool PER_PACKET_PREAMBLE = {'true' if pre['per_packet'] else 'false'};",
                f"}}  // namespace profile_{name}", ""]
    return out


def _body_sizes() -> list[str]:
    out = ["// The always-present bytes of each reply and event body (a payload or text follows)."]
    for value, entry in sorted(bridle._enum_entries("msg_type").items()):
        type_name = bridle.body_types().get(entry["id"])
        if type_name and not bridle.is_command(value):
            out.append(f"static constexpr size_t {entry['id'].upper()}_BODY_FIXED_BYTES = "
                       f"{_fixed_body_bytes(type_name)};")
    out.append(f"/// Bytes of a `radio` info TLV value (.ksy type `radio_descriptor`).")
    out.append(f"static constexpr size_t RADIO_DESCRIPTOR_BYTES = {_fixed_body_bytes('radio_descriptor')};")
    out += ["/// Bytes of a firmware image header, the body of `fw_begin` (SPECIFICATION.md section 3.3).",
            f"static constexpr size_t IMAGE_HEADER_BYTES = {bridle.IMAGE_HEADER_BYTES};",
            "/// Most data bytes one `fw_data` carries.",
            f"static constexpr size_t FW_DATA_MAX_BYTES = {bridle.FW_DATA_MAX_BYTES};",
            "/// A loader's `ready` carries this `proto_major`, and `proto_minor` is the loader protocol's revision.",
            f"static constexpr uint8_t LOADER_PROTO_MAJOR = {bridle.LOADER_PROTO_MAJOR};",
            f"static constexpr uint8_t LOADER_REVISION = {bridle.LOADER_REVISION};"]
    for _, entry in sorted(bridle._enum_entries("info_id").items()):
        if "-max-bytes" in entry:
            out.append(f"/// Longest `{entry['id']}` info string the spec allows.")
            out.append(f"static constexpr size_t INFO_{entry['id'].upper()}_MAX_BYTES = {entry['-max-bytes']};")
    return out + [""]


def protocol_header() -> str:
    """The enum header text: see the module docstring."""
    out = [_BANNER.format(source=_KSY_NAME, command="gen-cpp-protocol").rstrip("\n"),
           "#pragma once", "", "#include <cstddef>", "#include <cstdint>", ""] + _open_namespace(DEFAULT_NAMESPACE)
    out += [f"/// Protocol version this header was generated for (`-protocol-version` {bridle.PROTO_VERSION}).",
            f"static constexpr uint8_t PROTO_MAJOR = {bridle.PROTO_MAJOR};",
            f"static constexpr uint8_t PROTO_MINOR = {bridle.PROTO_MINOR};", ""]
    out += _direction_functions() + _field_indices() + _profile_constants() + _body_sizes()
    for enum in bridle.KSY["enums"]:
        storage = _enum_storage(enum)
        out.append(f"/// .ksy enum `{enum}`.")
        out.append(f"enum class {_camel(enum)} : {storage} {{")
        for value, entry in sorted(bridle._enum_entries(enum).items()):
            doc = _comment(entry.get("doc", ""))
            out.append(f"  {entry['id'].upper()} = 0x{value:02X}," + (f"  ///< {doc}" if doc else ""))
        out += ["};", ""]
    for name, width, bits in _bit_groups():
        storage = f"uint{width}_t"
        out.append(f"/// Bit masks of .ksy `{name}` ({width} bits; bits not listed are reserved and sent as 0).")
        out.append(f"namespace {name} {{")
        for field, bit, doc in bits:
            doc = _comment(doc)
            out.append(f"static constexpr {storage} {field.upper()} = {storage}(1) << {bit};"
                       + (f"  ///< {doc}" if doc else ""))
        out += [f"}}  // namespace {name}", ""]
    out += [f"}}  // namespace {DEFAULT_NAMESPACE}", ""]
    return "\n".join(out)


def _byte_array(name: str, data: bytes) -> str:
    rows = [", ".join(f"0x{b:02X}" for b in data[i:i + 16]) for i in range(0, len(data), 16)]
    return f"inline constexpr uint8_t {name}[] = {{\n    " + ",\n    ".join(rows) + ",\n};"


# === Scenarios: the co-processor's events, completed to whole messages ===

SCENARIO_PROFILE = "ieee802154_oqpsk_250k"
# What a scenario's simulated air puts on a received frame when the scenario does not say (the
# runner's `air` request defaults, SPECIFICATION.md §11.1).
_AIR_LEVEL_DBM = -60
# The start-latency bound of SPECIFICATION.md §5 for the scenario profile: the latest a `tx` without `at_time` may start.
_TX_START_LATENCY_US = next(e["-tx-latency-us"]["plain"] for e in bridle._enum_entries("phy_profile").values()
                            if e["id"] == SCENARIO_PROFILE)
_AIR_BYTE_US = 32  # 802.15.4 at 250 kb/s
_AIR_OVERHEAD_BYTES = 6  # preamble 4, SFD 1, PHR 1
_FCS_BYTES = 2


def _reply_types() -> set[str]:
    """Message types in the reply range that answer a command (not `ready`, which also starts with
    `cmd_seq` but is sent unsolicited after a boot)."""
    return {name for name, code in bridle.MSG_TYPE.items() if bridle.is_reply(code) and name != "ready"}


def _fcs(psdu: bytes) -> bytes:
    return bridle.crc16_kermit(psdu).to_bytes(2, "little")


def _air_payload(air: dict) -> bytes:
    """The `rx_frame` payload of an air frame: the PSDU plus the FCS the radio received (a bad one for
    `fcs: bad`)."""
    psdu = bytes.fromhex(air["psdu_hex"])
    fcs = _fcs(psdu)
    return psdu + (bytes(b ^ 0xFF for b in fcs) if air.get("fcs") == "bad" else fcs)


def complete_event(msg: str, fields: dict, when_us: int, host: dict | None, air: dict | None) -> dict:
    """The full field set of a co-processor message from the subset a scenario step names.

    A scenario step lists only the fields it asserts. Every other field takes a neutral value: 0
    or empty, except where the scenario itself implies one, in which case it takes that:

    - ``rx_frame``: the payload, frequency and end time of the next air frame on the asserted frequency
      (``air``), RSSI -60 dBm, LQI 0, CRC ``ok``;
    - ``tx_done``: the main frame starts one start-latency bound (1 ms) after the answered ``tx``
      and lasts as long as its payload takes on air; ``strobe_sent`` is the strobe's count;
    - ``error(channel_busy)``: ``detail`` is the answered ``tx``'s threshold, the lowest level that
      counts as busy;
    - ``rx_start`` / ``rx_abort``: the step's time and frequency.
    """
    f = dict(fields)
    host_fields = host["fields"] if host else {}
    if msg == "rx_frame":
        f.setdefault("radio", 0)
        f.setdefault("freq_hz", air["freq_hz"] if air else 0)
        f.setdefault("t_sync_us", air["end_us"] if air else when_us)
        f.setdefault("rssi_dbm", _AIR_LEVEL_DBM)
        f.setdefault("lqi", 0)
        f.setdefault("fcs", "bad" if air and air.get("fcs") == "bad" else "ok")
        f.setdefault("payload", _air_payload(air).hex() if air else "")
    elif msg == "rx_abort":
        f.setdefault("radio", 0)
        f.setdefault("t_us", when_us)
        f.setdefault("freq_hz", 0)
        f.setdefault("reason", "no_end_after_sync")
    elif msg == "rx_start":
        f.setdefault("radio", 0)
        f.setdefault("t_us", when_us)
        f.setdefault("freq_hz", 0)
        f.setdefault("stage", "sync")
    elif msg == "tx_done":
        payload = bytes.fromhex(host_fields.get("payload", ""))
        start = (host["t_us"] if host else when_us) + _TX_START_LATENCY_US
        f.setdefault("radio", 0)
        f.setdefault("t_main_start_us", start)
        f.setdefault("t_main_end_us", start + (_AIR_OVERHEAD_BYTES + len(payload) + _FCS_BYTES) * _AIR_BYTE_US)
        f.setdefault("strobe_sent", host_fields.get("strobe", {}).get("count", 0))
        f.setdefault("strobe_late", 0)
    elif msg == "error":
        f.setdefault("detail", host_fields.get("cca_threshold_dbm", 0) & 0xFFFF
                     if f.get("code") == "channel_busy" else 0)
        if f.get("code") == "out_of_order":
            f.setdefault("expected_offset", 0)
    elif msg == "ack":
        pass
    elif msg == "params_ack":
        f.setdefault("radio", 0)
        f.setdefault("applied", [])
    elif msg == "rssi":
        f.setdefault("radio", 0)
        f.setdefault("rssi_dbm", _AIR_LEVEL_DBM)
    elif msg == "stats":
        for name in bridle.STATS_FIELDS:
            f.setdefault(name, 0)
    elif msg == "log":
        f.setdefault("level", "info")
        f.setdefault("text", "")
    elif msg == "rx_overflow":
        f.setdefault("dropped", 1)
    else:
        raise ValueError(f"no neutral values for a scenario event of type {msg}")
    if msg in _reply_types():
        f.setdefault("cmd_seq", host["seq"] if host else 0)
    return f


def scenario_events(scenario: dict) -> tuple[list[dict], list[dict]]:
    """(host steps, events) of one scenario, both in the order it lists them.

    Each host step is ``{"t_us", "msg_type", "seq"}``. Each event is ``{"t_us", "answers",
    "message"}``: the time it is due (the step's deadline, the latest the spec allows), the index of
    the host step it answers (-1 for an unsolicited one) and the full decoded message with event
    counter 0. A run of ``count`` events is expanded to its ``max`` members.
    """
    hosts = [{"t_us": st["t_us"], "msg_type": st["host"]["msg_type"], "seq": st["host"]["seq"],
              "fields": st["host"]["fields"]} for st in scenario["steps"] if "host" in st]
    air = [st["air"] for st in scenario["steps"] if "air" in st]
    used: set[int] = set()
    replies = _reply_types()
    events = []
    for st in scenario["steps"]:
        if "expect" not in st:
            continue
        exp = st["expect"]
        msg = exp["msg_type"]
        for _ in range(exp.get("count", {}).get("max", 1)):
            answers = -1
            host = None
            if msg in replies or msg == "ready":
                wanted = exp["fields"].get("cmd_seq")
                candidates = [i for i, h in enumerate(hosts) if wanted is None and h["t_us"] <= st["t_us"]
                              or h["seq"] == wanted]
                if not candidates:
                    raise ValueError(f"{scenario['name']}: {msg} at {st['t_us']} µs answers no host step")
                answers = candidates[-1]
                host = hosts[answers]
            matched = None
            if msg == "rx_frame":
                freq = exp["fields"].get("freq_hz")
                for i, frame in enumerate(air):
                    if i not in used and (freq is None or frame["freq_hz"] == freq):
                        matched = frame
                        used.add(i)
                        break
            fields = complete_event(msg, exp["fields"], st["t_us"], host, matched)
            decoded, _ = bridle.frame(bridle.MSG_TYPE[msg], 0, bridle.encode_body(msg, fields))
            events.append({"t_us": st["t_us"], "answers": answers, "message": decoded})
    return hosts, events


def scenarios_header(scenarios_path: Path) -> str:
    """The scenario-table header text for a scenarios.yaml: see the module docstring."""
    data = yaml.safe_load(scenarios_path.read_text())
    out = [_BANNER.format(source=scenarios_path.name, command="gen-cpp-scenarios").rstrip("\n"),
           "#pragma once", "", "#include <cstddef>", "#include <cstdint>", ""] + _open_namespace(DEFAULT_NAMESPACE)
    out += ["/// A command the host sends in a scenario (SPECIFICATION.md \u00a712), in the order the scenario lists them.",
            "struct ScenarioHostStep {",
            "  uint32_t t_us;      ///< Scenario time at which the co-processor has received it.",
            "  uint8_t msg_type;   ///< .ksy `msg_type`.",
            "  uint8_t seq;        ///< The scenario's command id; a driver sends its own.",
            "};", "",
            "/// A message the co-processor emits in a scenario, complete with CRC.",
            "///",
            "/// Byte 1 of `message` is the message counter and, for a reply, byte 2 the answered command's",
            "/// `seq`: both belong to the scenario's own numbering, so a player rewrites them to match the",
            "/// driver under test and recomputes the CRC.",
            "struct ScenarioEvent {",
            "  uint32_t t_us;             ///< Scenario time it is due: the latest the spec allows.",
            "  int16_t answers_host_step; ///< Index into the host steps for a reply, -1 for an unsolicited event.",
            "  const uint8_t *message;    ///< Decoded message: msg_type, seq, body, crc.",
            "  size_t message_len;",
            "};", "",
            "/// One 802.15.4 scenario: what the host sends and the events a conforming co-processor answers with.",
            "struct Scenario {",
            "  const char *name;",
            "  const ScenarioHostStep *host;",
            "  size_t host_count;",
            "  const ScenarioEvent *events;",
            "  size_t event_count;",
            "};", ""]
    entries = []
    index = 0
    for scenario in data["scenarios"]:
        if scenario["profile"] != SCENARIO_PROFILE:
            continue
        hosts, events = scenario_events(scenario)
        out.append(f"// {scenario['name']}")
        for j, event in enumerate(events):
            out.append(_byte_array(f"SCENARIO_{index}_EVENT_{j}", event["message"]))
        out.append(f"inline constexpr ScenarioHostStep SCENARIO_{index}_HOST[] = {{")
        out += [f"    {{{h['t_us']}, 0x{bridle.MSG_TYPE[h['msg_type']]:02X}, {h['seq']}}},  // {h['msg_type']}"
                for h in hosts] or ["    {0, 0, 0},"]
        out += ["};", f"inline constexpr ScenarioEvent SCENARIO_{index}_EVENTS[] = {{"]
        for j, event in enumerate(events):
            name = bridle._name(bridle.MSG_TYPE, event["message"][0])
            out.append(f"    {{{event['t_us']}, {event['answers']}, SCENARIO_{index}_EVENT_{j}, "
                       f"{len(event['message'])}}},  // {name}")
        out += ["};", ""]
        entries.append(f'    {{"{scenario["name"]}", SCENARIO_{index}_HOST, {len(hosts)}, '
                       f"SCENARIO_{index}_EVENTS, {len(events)}}},")
        index += 1
    out += [f"/// The {SCENARIO_PROFILE} scenarios of {scenarios_path.name}, protocol {data['protocol']}, in file order.",
            "inline constexpr Scenario SCENARIOS[] = {"] + entries + ["};",
            "inline constexpr size_t SCENARIO_COUNT = sizeof(SCENARIOS) / sizeof(SCENARIOS[0]);", "",
            f"}}  // namespace {DEFAULT_NAMESPACE}", ""]
    return "\n".join(out)


def _identifier(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").upper()


def sessions_header(sessions: list[tuple[str, dict]], namespace: str = DEFAULT_NAMESPACE) -> str:
    """The session-table header text for (name, recording) pairs: see the module docstring."""
    out = ["// GENERATED from session recordings by bridle-session gen-cpp -- DO NOT EDIT.",
           "#pragma once", "", "#include <cstddef>", "#include <cstdint>", ""] + _open_namespace(namespace)
    out += ["/// One message of a recorded session, as it was on the link (decoded, CRC included).",
            "struct SessionMessage {",
            "  bool from_host;        ///< true = host to co-processor.",
            "  uint32_t host_ms;      ///< The host's millisecond clock when it sent or received it.",
            "  const uint8_t *bytes;  ///< msg_type, seq, body, crc.",
            "  size_t len;",
            "};", "",
            "/// A recorded conversation.",
            "struct Session {",
            "  const char *name;",
            "  const char *origin;       ///< The recording's `source.origin`, or \"\" when it has none.",
            "  const char *description;  ///< The recording's `source.description`, or \"\".",
            "  const char *firmware_version;  ///< From the header's first `ready`, or \"\".",
            "  const char *board;",
            "  const SessionMessage *messages;",
            "  size_t message_count;",
            "};", ""]
    entries = []
    for index, (name, recording) in enumerate(sessions):
        prefix = f"SESSION_{index}"
        out.append(f"// {name}")
        rows = []
        for j, message in enumerate(recording["messages"]):
            data = bytes.fromhex(message["hex"])
            out.append(_byte_array(f"{prefix}_MESSAGE_{j}", data))
            rows.append(f"    {{{'true' if message['dir'] == 'host_to_coproc' else 'false'}, {message['host_ms']}, "
                        f"{prefix}_MESSAGE_{j}, {len(data)}}},")
        out.append(f"inline constexpr SessionMessage {prefix}_MESSAGES[] = {{")
        out += rows or ["    {false, 0, nullptr, 0},"]
        out += ["};", ""]
        source = recording.get("source") or {}
        header = recording.get("header") or {}

        def quote(value):
            return '"' + str(value or "").replace("\\", "\\\\").replace('"', '\\"') + '"'

        entries.append(f"    {{{quote(name)}, {quote(source.get('origin'))}, {quote(source.get('description'))}, "
                       f"{quote(header.get('firmware_version'))}, {quote(header.get('board'))}, {prefix}_MESSAGES, "
                       f"{len(rows)}}},")
    out += ["/// The recorded sessions handed to gen-cpp, in the order given.",
            "inline constexpr Session SESSIONS[] = {"] + (entries or ['    {"", "", "", "", "", nullptr, 0},']) + [
            "};", f"inline constexpr size_t SESSION_COUNT = {len(entries)};", "",
            f"}}  // namespace {namespace}", ""]
    return "\n".join(out)


def vectors_header(vectors_path: Path) -> str:
    """The vector-table header text for a vectors.yaml: see the module docstring."""
    data = yaml.safe_load(vectors_path.read_text())
    out = [_BANNER.format(source=vectors_path.name, command="gen-cpp-vectors").rstrip("\n"),
           "#pragma once", "", "#include <cstddef>", "#include <cstdint>", ""] + _open_namespace(DEFAULT_NAMESPACE)
    out += ["/// Which way a vector's message travels; invalid link frames apply to `EITHER`.",
            "enum class VectorDirection : uint8_t { HOST_TO_COPROC, COPROC_TO_HOST, EITHER };", "",
            "/// One entry of vectors.yaml. `decoded` is the message between COBS decoding and the delimiter",
            "/// (msg_type, seq, body, crc); `wire` is the link frame, the encoded message including its 0x00 delimiter.",
            "/// An invalid vector has only `wire` and `reject_reason`.",
            "struct Vector {",
            "  const char *name;",
            "  VectorDirection direction;",
            "  bool valid;",
            "  const char *msg_type_name;  ///< .ksy `msg_type` id; nullptr when invalid.",
            "  uint8_t msg_type;",
            "  uint8_t seq;",
            "  const uint8_t *decoded;  ///< nullptr when invalid.",
            "  size_t decoded_len;",
            "  const uint8_t *wire;",
            "  size_t wire_len;",
            "  const char *reject_reason;  ///< nullptr when valid.",
            "};", ""]
    entries = []
    for index, vec in enumerate(data["vectors"]):
        wire = bytes.fromhex(vec["wire_hex"])
        out.append(f"// {vec['name']}")
        out.append(_byte_array(f"VECTOR_{index}_WIRE", wire))
        direction = vec["direction"].upper()
        if vec["valid"]:
            decoded = bytes.fromhex(vec["decoded_hex"])
            out.append(_byte_array(f"VECTOR_{index}_DECODED", decoded))
            entries.append(f'    {{"{vec["name"]}", VectorDirection::{direction}, true, "{vec["msg_type"]}", '
                           f'0x{bridle.MSG_TYPE[vec["msg_type"]]:02X}, {vec["seq"]}, VECTOR_{index}_DECODED, '
                           f'{len(decoded)}, VECTOR_{index}_WIRE, {len(wire)}, nullptr}},')
        else:
            entries.append(f'    {{"{vec["name"]}", VectorDirection::{direction}, false, nullptr, 0, 0, nullptr, 0, '
                           f'VECTOR_{index}_WIRE, {len(wire)}, "{vec["reject_reason"]}"}},')
        out.append("")
    out += [f"/// Every vector of {vectors_path.name}, protocol {data['protocol']}, in file order.",
            "inline constexpr Vector VECTORS[] = {"] + entries + ["};",
            "inline constexpr size_t VECTOR_COUNT = sizeof(VECTORS) / sizeof(VECTORS[0]);", "",
            f"}}  // namespace {DEFAULT_NAMESPACE}", ""]
    return "\n".join(out)
