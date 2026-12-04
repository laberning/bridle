#!/usr/bin/env python3
"""Bridle session recordings: build them from a host's trace log, and check them against the spec.

    bridle-session from-log LOG [-o OUT] [--host-version V] [--source-origin O --source-recorded-by W
                            --source-description D]
        Read the trace lines (SPECIFICATION.md §12.1) of a log, join split messages, check each message's
        CRC and decode it with the reference codec, and write a session recording
        (session.schema.yaml) to OUT or stdout. A host command whose body does not decode is kept
        by its type number, without fields. The three --source-* options, given together, record
        where the trace came from (the recording's `source` block).
    bridle-session validate FILE...
        Test recordings against session.schema.yaml (needs the jsonschema package).
    bridle-session gen-cpp OUT.h [--namespace NS] FILE...
        Render recordings as a constexpr C++ table (cpp_gen.py) for a host's playback tests.
    bridle-session check FILE
        The session linter: test a recording, or a trace log directly, against every rule of the
        spec a trace can show (SPECIFICATION.md §12.1). A migrated recording is tested against the rules
        of the version it was recorded at. Prints one line per violation; exit 0 when there is
        none, 1 otherwise.
    bridle-session migrate IN [-o OUT] [--to X.Y]
        Rewrite a recording for a later protocol version, one version at a time (migrate.py,
        SPECIFICATION.md §12.1), and validate the result.

Everything about the bytes (framing, CRC, field layout, codes) and the replies each command needs
(bridle.command_replies(), from the .ksy) comes from bridle.py, so this module holds only the trace
format and the rules. Dependency: PyYAML.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import bridle
from ._data import data_path

TRACE_MARK = "[bridle]"
_TRACE_RE = re.compile(r"\[bridle\] (?P<dir>[<>]) (?P<ms>\d+) (?:(?P<part>\d+)/(?P<parts>\d+) )?(?P<hex>[0-9A-Fa-f]+)\s*$")
_DIRS = {">": "host_to_coproc", "<": "coproc_to_host"}
PART_HEX_DIGITS = 256  # SPECIFICATION.md §12.1: a part carries at most 128 bytes
REPLY_DEADLINE_MS = 2000  # the longest a command may wait for its reply (a boot `ready`, check C1)
HEARTBEAT_MS = 30_000 + 2_000  # SPECIFICATION.md §7: a host sends a command at least every 30 s; the margin is host jitter

# The first protocol version each linter rule applies to (SPECIFICATION.md §12.1). A recording migrated from an
# earlier version is checked only against the rules that existed then: its host could not have known the later ones.
RULE_SINCE = {"counter": "0.5", "unanswered": "0.5", "cmd_seq": "0.5", "ordering": "0.5", "t_us": "0.5",
              "strobe": "0.5", "retune": "0.5", "heartbeat": "0.6"}


class TraceError(ValueError):
    """A trace that cannot be turned into a recording; the message names the line."""


# === Trace -> recording ===

def trace_messages(text: str) -> list[tuple[int, str, int, bytes]]:
    """(line number, direction, host ms, decoded message) of every trace line, split messages joined."""
    out, pending = [], None
    for line_no, line in enumerate(text.splitlines(), start=1):
        if TRACE_MARK not in line:
            continue
        match = _TRACE_RE.search(line)
        if match is None:
            raise TraceError(f"line {line_no}: malformed trace line: {line.strip()!r}")
        direction, ms, hex_text = _DIRS[match["dir"]], int(match["ms"]), match["hex"]
        if len(hex_text) % 2:
            raise TraceError(f"line {line_no}: odd number of hex digits")
        if match["part"] is None:
            if pending is not None:
                raise TraceError(f"line {pending[0]}: split message ends after part {pending[3]} of {pending[4]}")
            out.append((line_no, direction, ms, bytes.fromhex(hex_text)))
            continue
        part, parts = int(match["part"]), int(match["parts"])
        if len(hex_text) > PART_HEX_DIGITS:
            raise TraceError(f"line {line_no}: a part carries at most {PART_HEX_DIGITS} hex digits")
        if part == 1 and pending is None:
            pending = [line_no, direction, ms, 1, parts, hex_text]
        elif pending is not None and (part, parts, direction, ms) == (pending[3] + 1, pending[4], pending[1], pending[2]):
            pending[3], pending[5] = part, pending[5] + hex_text
        else:
            raise TraceError(f"line {line_no}: part {part}/{parts} does not continue the split message before it")
        if pending[3] == pending[4]:
            out.append((pending[0], pending[1], pending[2], bytes.fromhex(pending[5])))
            pending = None
    if pending is not None:
        raise TraceError(f"line {pending[0]}: split message ends after part {pending[3]} of {pending[4]}")
    return out


def _header(messages: list[dict], host_version: str | None) -> dict:
    ready = next((m["fields"] for m in messages if m["msg_type"] == "ready"), None)
    info = ready.get("info", []) if ready else []

    def first(name):
        return next((item["value"] for item in info if item["id"] == name), None)

    return {"host_version": host_version, "firmware_version": first("fw_version"), "board": first("board"),
            "mcu": ready.get("mcu") if ready else None,
            "proto": f"{ready['proto_major']}.{ready['proto_minor']}" if ready else None,
            "reset_cause": first("reset_cause"),
            "radios": [item["value"] for item in info if item["id"] == "radio"]}


SOURCE_ORIGINS = ("own-hardware", "github-issue", "contributor", "synthetic-bootstrap", "reference-material")


def from_log(text: str, host_version: str | None = None, source: dict | None = None) -> dict:
    """The session recording of a trace. Raises TraceError on a malformed line or message.

    `source` (origin, recorded_by, description) becomes the recording's `source` block."""
    messages = []
    for line_no, direction, ms, decoded in trace_messages(text):
        try:
            msg_type, seq, fields = bridle.decode_message(decoded)
        except (ValueError, KeyError) as exc:
            if direction != "host_to_coproc":
                raise TraceError(f"line {line_no}: message {decoded.hex()} does not decode: {exc}") from exc
            # A command whose body does not match its layout is one the co-processor answers
            # `malformed` (SPECIFICATION.md §2.2). It stays in the conversation by its type number, like a
            # type the spec does not define, so that the answer has something to answer.
            try:
                msg_type, seq, _ = bridle.parse_message(decoded)
            except ValueError as framing:
                raise TraceError(f"line {line_no}: message {decoded.hex()} does not decode: {framing}") from exc
            fields = {}
        messages.append({"dir": direction, "host_ms": ms, "hex": decoded.hex(), "msg_type": msg_type, "seq": seq,
                         "fields": fields})
    recording = {"protocol": bridle.PROTO_VERSION, "header": _header(messages, host_version)}
    if source is not None:
        recording["source"] = source
    recording["messages"] = messages
    return recording


# === The linter ===

def _event_time(name: str, fields: dict) -> int:
    """The co-processor time a reception event carries: `rx_frame` names it `t_sync_us`, `rx_start` and
    `rx_abort` name it `t_us` (spec §3.2)."""
    return fields["t_sync_us"] if name == "rx_frame" else fields["t_us"]


def _after(a: int, b: int) -> bool:
    """True when co-processor time `a` is later than `b` on the wrapping u32 µs clock."""
    return 0 < (a - b) % (1 << 32) < (1 << 31)


# `t_us` is a wrapping u32 clock that spec §2 gives "only for differences between nearby events": two
# events further apart than this (by the host's clock) are not compared, since a wrapped difference over
# half the clock's period (35.8 minutes) says nothing.
NEARBY_MS = 30 * 60 * 1000


@dataclass
class Violation:
    index: int
    host_ms: int
    rule: str
    text: str

    def __str__(self) -> str:
        return f"message {self.index} ({self.host_ms} ms): {self.rule}: {self.text}"


@dataclass
class _Command:
    index: int
    msg: dict
    answered: bool = False
    replies: set = field(default_factory=set)


def version_tuple(text: str) -> tuple[int, int]:
    """("major.minor") as a comparable pair."""
    major, minor = text.split(".")
    return int(major), int(minor)


class _Linter:
    def __init__(self, messages: list[dict], recorded_at: str | None = None):
        self.messages = messages
        # A rule newer than the version the recording was made at is not applied (RULE_SINCE).
        self.applies = {rule: recorded_at is None or version_tuple(since) <= version_tuple(recorded_at)
                        for rule, since in RULE_SINCE.items()}
        self.last_command_ms: int | None = None  # the host's last command (or the last boot): the heartbeat rule
        self.violations: list[Violation] = []
        self.replies = bridle.command_replies()
        self.commands: dict[int, _Command] = {}  # by seq, the latest command with that seq
        self.last_event_seq: int | None = None
        self.last_t: dict[int, tuple[int, int]] = {}  # per radio: the last event's t_us and host_ms
        self.tx_windows: dict[int, tuple[int, int, int]] = {}  # per radio: the last tx_done's main frame and its host_ms
        self.forced_retune: set[int] = set()  # radios with a forced rx_on since their last frame event

    def flag(self, index: int, rule: str, text: str) -> None:
        if not self.applies[rule]:
            return
        self.violations.append(Violation(index, self.messages[index]["host_ms"], rule, text))

    def run(self) -> list[Violation]:
        for index, msg in enumerate(self.messages):
            if msg["dir"] == "host_to_coproc":
                self.command(index, msg)
            else:
                self.event(index, msg)
        if self.messages:
            self.heartbeat(len(self.messages) - 1)  # a recording that ends in host silence
        self.unanswered()
        return sorted(self.violations, key=lambda v: v.index)

    def heartbeat(self, index: int) -> None:
        """Flag the host's silence up to message `index`: no command for longer than HEARTBEAT_MS since the
        last command or boot, the link being up (§7)."""
        now = self.messages[index]["host_ms"]
        if self.last_command_ms is not None and now - self.last_command_ms > HEARTBEAT_MS:
            self.flag(index, "heartbeat", f"the host sent no command for {now - self.last_command_ms} ms "
                                          f"(at most {HEARTBEAT_MS - 2000} ms plus a margin)")
            self.last_command_ms = now  # one report per gap

    def command(self, index: int, msg: dict) -> None:
        self.heartbeat(index)
        self.last_command_ms = msg["host_ms"]
        if msg["seq"] == 0:
            self.flag(index, "cmd_seq", f"{msg['msg_type']} uses seq 0, which marks unsolicited events")
        self.commands[msg["seq"]] = _Command(index, msg)
        if msg["msg_type"] == "rx_on" and msg["fields"].get("force"):
            self.forced_retune.add(msg["fields"]["radio"])

    def event(self, index: int, msg: dict) -> None:
        name, f = msg["msg_type"], msg["fields"]
        boot = name == "ready" and f.get("cmd_seq") == 0
        # A takeover restarts the protocol state and the counter like a boot (§2.1). Every later `ready` until the next
        # reboot reports the same cause, but continues the counter: only a `ready` at 0 is the takeover itself.
        takeover = name == "ready" and not boot and _reset_cause(f) == "link_takeover" and msg["seq"] == 0
        if boot or takeover:
            self.boot(index, msg)
        elif self.last_event_seq is not None and msg["seq"] != (self.last_event_seq + 1) % 256:
            self.flag(index, "counter", f"message counter goes from {self.last_event_seq} to {msg['seq']}")
        self.last_event_seq = msg["seq"]
        if "cmd_seq" in f and f["cmd_seq"] != 0:
            self.reply(index, name, f)
        elif "cmd_seq" in f and not boot and not (name == "error" and f["code"] == "radio_fault"):
            self.flag(index, "cmd_seq", f"{name} carries cmd_seq 0, which only the boot ready and a radio_fault error may")
        radio = f.get("radio")
        if name in ("rx_start", "rx_frame", "rx_abort"):
            # An rx the ordering rule already explains would read as time running back as well.
            if not self.during_own_tx(index, name, f):
                self.monotonic(index, radio, _event_time(name, f))
            if name == "rx_abort" and f["reason"] == "forced_retune" and radio not in self.forced_retune:
                self.flag(index, "retune", f"rx_abort(forced_retune) on radio {radio} without a forced rx_on")
            if name != "rx_start":
                self.forced_retune.discard(radio)
        elif name == "tx_done":
            self.tx_done(index, f)

    def boot(self, index: int, msg: dict) -> None:
        if msg["seq"] != 0:
            self.flag(index, "counter", f"a boot ready carries message counter {msg['seq']}, not 0")
        if self.messages[index]["fields"].get("cmd_seq") == 0:
            self.last_command_ms = msg["host_ms"]  # the host starts over after a boot
        for command in self.commands.values():
            command.answered = True  # a reboot drops what was pending; the boot itself is visible
        self.last_t.clear()
        self.tx_windows.clear()
        self.forced_retune.clear()

    def reply(self, index: int, name: str, f: dict) -> None:
        command = self.commands.get(f["cmd_seq"])
        if command is None:
            self.flag(index, "cmd_seq", f"{name} answers cmd_seq {f['cmd_seq']}, which no command used")
            return
        wanted = self.replies.get(command.msg["msg_type"], set())
        if name != "error" and name not in wanted:
            self.flag(index, "cmd_seq", f"{name} answers {command.msg['msg_type']} (seq {f['cmd_seq']}), "
                                        f"which needs {' or '.join(sorted(wanted)) or 'no specific reply'} or error")
        elif command.replies:
            self.flag(index, "cmd_seq", f"a second reply ({name}) answers {command.msg['msg_type']} "
                                        f"(seq {f['cmd_seq']}): every command gets exactly one")
        command.answered = True
        command.replies.add(name)
        if name == "tx_done":
            self.strobe(index, command.msg["fields"], f)

    def unanswered(self) -> None:
        end = self.messages[-1]["host_ms"] if self.messages else 0
        for command in self.commands.values():
            name = command.msg["msg_type"]
            if not command.answered and end - command.msg["host_ms"] >= REPLY_DEADLINE_MS:
                self.flag(command.index, "unanswered", f"{name} (seq {command.msg['seq']}) got no reply")

    def nearby(self, index: int, then_ms: int) -> bool:
        """True when message `index` is within NEARBY_MS of host time `then_ms`, so their `t_us` compare."""
        return self.messages[index]["host_ms"] - then_ms <= NEARBY_MS

    def monotonic(self, index: int, radio: int, t_us: int) -> None:
        last = self.last_t.get(radio)
        if last is not None and self.nearby(index, last[1]) and _after(last[0], t_us):
            self.flag(index, "t_us", f"radio {radio} time goes back from {last[0]} to {t_us} µs")
        self.last_t[radio] = (t_us, self.messages[index]["host_ms"])

    def during_own_tx(self, index: int, name: str, f: dict) -> bool:
        """Flag an rx_frame after a tx_done that the ordering rule (§6) puts before it; True if flagged."""
        window = self.tx_windows.get(f["radio"])
        if window is None:
            return False
        start, end, done_ms = window
        # The window serves until a frame after the transmission's end is seen, or until `t_us` can no
        # longer be compared with it (NEARBY_MS).
        at = _event_time(name, f)
        if not self.nearby(index, done_ms) or _after(at, end):
            del self.tx_windows[f["radio"]]
            return False
        if name != "rx_frame":
            return False
        if _after(start, at):
            self.flag(index, "ordering", f"rx_frame of a frame at {at} µs follows the tx_done of a transmission "
                                         f"that started at {start} µs")
        elif not _after(at, end):
            self.flag(index, "ordering", f"radio {f['radio']} reports a frame at {at} µs during its own "
                                         f"transmission ({start}..{end} µs)")
        else:
            return False
        return True

    def tx_done(self, index: int, f: dict) -> None:
        start, end = f["t_main_start_us"], f["t_main_end_us"]
        if _after(start, end):
            self.flag(index, "t_us", f"tx_done ends ({end} µs) before it starts ({start} µs)")
        self.monotonic(index, f["radio"], start)
        host_ms = self.messages[index]["host_ms"]
        self.last_t[f["radio"]] = (end, host_ms)
        self.tx_windows[f["radio"]] = (start, end, host_ms)

    def strobe(self, index: int, tx: dict, done: dict) -> None:
        count = tx.get("strobe", {}).get("count", 0)
        sent, late = done["strobe_sent"], done["strobe_late"]
        if sent + late != count:
            self.flag(index, "strobe", f"tx asked for {count} strobe frame(s), tx_done reports {sent} sent + "
                                       f"{late} late")


def _reset_cause(ready_fields: dict) -> str | int | None:
    """The `reset_cause` info of decoded `ready` fields, None when it carries none."""
    return next((item["value"] for item in ready_fields.get("info", []) if item["id"] == "reset_cause"), None)


def check(recording: dict) -> list[Violation]:
    """Every rule violation in a session recording, in message order. A migrated recording is tested against
    the rules of the version it was recorded at (`migrated.from`); a trace, and any other recording, against all."""
    return _Linter(recording["messages"], recording.get("migrated", {}).get("from")).run()


def load(path: Path) -> dict:
    """A session recording from a recording file or, failing that, from a trace log."""
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        data = None
    return data if isinstance(data, dict) and "messages" in data else from_log(text)


class _NoAliasDumper(yaml.SafeDumper):
    """A recording repeats the radio descriptors of its header inside its messages; as YAML anchors
    those would read as noise, so every value is written out."""

    def ignore_aliases(self, data):
        return True


def hex_problems(recording: dict) -> list[str]:
    """What is wrong with the `hex` of a recording's messages: a hex string that does not frame (a CRC that
    does not match, as after an edit by hand) or that decodes to something other than the recorded type, seq and
    fields. A host command kept without fields because its body does not decode (SPECIFICATION.md §12.1) must still frame."""
    from . import migrate  # here, not at the top: migrate reads recordings through this module's schema

    problems = []
    for index, msg in enumerate(migrate.in_current_names(recording)["messages"]):
        try:
            decoded = bytes.fromhex(msg["hex"])
            try:
                got = bridle.decode_message(decoded)
            except (ValueError, KeyError):
                if msg["dir"] != "host_to_coproc" or msg["fields"]:
                    raise
                bridle.parse_message(decoded)  # an unknown or malformed command: only its framing must hold
                continue
        except (ValueError, KeyError) as exc:
            problems.append(f"message {index} ({msg['msg_type']}): hex does not decode: {exc}")
            continue
        if got != (msg["msg_type"], msg["seq"], msg["fields"]):
            problems.append(f"message {index}: hex decodes to {got[0]} seq {got[1]}, not the recorded {msg['msg_type']} "
                            f"seq {msg['seq']} and fields")
    return problems


def _named_for_schema(recording):
    """A recording as session.schema.yaml names its keys: one made before 0.9 keeps the names of its version on
    disk and is renamed for the check (migrate.in_current_names). Anything that is not a recording is returned as
    it is, for the schema to refuse."""
    from . import migrate

    try:
        return migrate.in_current_names(recording)
    except (KeyError, TypeError, ValueError, AttributeError):
        return recording


def validate_files(paths: list[Path]) -> int:
    """Check recordings against session.schema.yaml and their `hex` against their fields; 0 when all are valid,
    1 otherwise."""
    import jsonschema

    schema = yaml.safe_load(data_path("session.schema.yaml").read_text())
    status = 0
    for path in paths:
        recording = yaml.safe_load(path.read_text(encoding="utf-8"))
        try:
            jsonschema.validate(_named_for_schema(recording), schema)
        except jsonschema.ValidationError as exc:
            print(f"{path}: {'/'.join(str(p) for p in exc.absolute_path) or '<root>'}: {exc.message}")
            status = 1
            continue
        for problem in hex_problems(recording):
            print(f"{path}: {problem}")
            status = 1
    return status


def migrate_file(path: Path, output: Path | None, to: str | None) -> int:
    """Migrate one recording (migrate.py) and validate the result; 0 on success, 1 when a step refuses or the
    result does not validate. A recording already at the target is left alone and says so."""
    from . import migrate

    recording, raw = migrate.load_text(path)
    problems = hex_problems(recording)
    if problems:
        print(f"{path}: not migrated, it does not validate: {problems[0]}")
        return 1
    try:
        migrated, steps = migrate.migrate(recording, raw, to)
    except migrate.MigrationRefused as refused:
        print(f"{path}: refused: {refused}")
        return 1
    if not steps:
        print(f"{path}: already at protocol {recording['protocol']}, nothing to do")
        return 0
    text = yaml.dump(migrated, Dumper=_NoAliasDumper, sort_keys=False, allow_unicode=True, width=100)
    target = output or path
    target.write_text(text)
    if validate_files([target]):
        return 1
    print(f"{path}: migrated {' '.join(steps)} -> {target}")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="bridle-session", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    log = sub.add_parser("from-log", help="build a session recording from a trace log")
    log.add_argument("log", type=Path)
    log.add_argument("-o", "--output", type=Path)
    log.add_argument("--host-version")
    log.add_argument("--source-origin", choices=SOURCE_ORIGINS)
    log.add_argument("--source-recorded-by")
    log.add_argument("--source-description")
    sub.add_parser("check", help="lint a session recording or a trace log").add_argument("file", type=Path)
    validate = sub.add_parser("validate", help="test recordings against session.schema.yaml")
    validate.add_argument("files", nargs="+", type=Path)
    mig = sub.add_parser("migrate", help="rewrite a recording for a later protocol version")
    mig.add_argument("file", type=Path)
    mig.add_argument("-o", "--output", type=Path, help="default: rewrite FILE in place")
    mig.add_argument("--to", metavar="X.Y", help="default: the current protocol version")
    cpp = sub.add_parser("gen-cpp", help="render recordings as a C++ table")
    cpp.add_argument("out", type=Path)
    cpp.add_argument("--namespace", default=None)
    cpp.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args(argv[1:])
    try:
        if args.command == "validate":
            return validate_files(args.files)
        if args.command == "migrate":
            return migrate_file(args.file, args.output, args.to)
        if args.command == "gen-cpp":
            from . import cpp_gen  # imports this module's sibling only when needed
            namespace = args.namespace or cpp_gen.DEFAULT_NAMESPACE
            args.out.write_text(cpp_gen.sessions_header([(p.stem, load(p)) for p in args.files], namespace))
            return 0
        if args.command == "from-log":
            given = [args.source_origin, args.source_recorded_by, args.source_description]
            if any(given) and not all(given):
                parser.error("--source-origin, --source-recorded-by and --source-description go together")
            source = ({"origin": args.source_origin, "recorded_by": args.source_recorded_by,
                       "description": args.source_description} if all(given) else None)
            text = yaml.dump(from_log(args.log.read_text(encoding="utf-8", errors="replace"),
                                      args.host_version, source),
                             Dumper=_NoAliasDumper, sort_keys=False, allow_unicode=True, width=100)
            if args.output:
                args.output.write_text(text)
            else:
                sys.stdout.write(text)
            return 0
        recording = load(args.file)
        violations = check(recording)
    except TraceError as exc:
        print(f"bridle-session: {exc}", file=sys.stderr)
        return 2
    for violation in violations:
        print(violation)
    if not violations:
        print(f"ok: {len(recording['messages'])} messages")  # a pass says so: silence reads as "did it run?"
    return 1 if violations else 0


def cli() -> int:
    """Console-script entry point."""
    return main(sys.argv)


if __name__ == "__main__":
    sys.exit(cli())
