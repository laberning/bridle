"""benchkit: the trace writer, the boot and the set-up a bench tool starts with, against the in-process
co-processor of fake_world.py."""

from __future__ import annotations

import argparse
import io
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from bridle import bridle
from bridle import benchkit
from bridle import conformance
from bridle import session
from bridle.testing import fake_world, stub_coproc

EVENT_MASK = {"frame_start": True, "crc_error_rx": True}


class Trace(unittest.TestCase):
    def test_a_short_message_is_one_line(self):
        recording = [{"dir": "host_to_coproc", "host_ms": 1234, "hex": "0711004c00"},
                     {"dir": "coproc_to_host", "host_ms": 1236, "hex": "862a1100a5decf"}]
        self.assertEqual(benchkit.trace_lines(recording),
                         ["[bridle] > 1234 0711004c00", "[bridle] < 1236 862a1100a5decf"])  # spec §12.1's example

    def test_a_long_message_is_split_into_numbered_parts_with_the_same_time(self):
        text = "89" + "2b03" + "78" * 140 + "2745"  # a 145-byte log
        lines = benchkit.trace_lines([{"dir": "coproc_to_host", "host_ms": 1240, "hex": text}])
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("[bridle] < 1240 1/2 892b03"))
        self.assertTrue(lines[1].startswith("[bridle] < 1240 2/2 "))
        self.assertEqual(lines[0].split(" ", 4)[4] + lines[1].split(" ", 4)[4], text)
        self.assertEqual(len(lines[0].split(" ", 4)[4]), benchkit.TRACE_PART_HEX)

    def test_an_empty_recording_is_no_lines(self):
        self.assertEqual(benchkit.trace_lines([]), [])

    def test_a_written_trace_passes_the_session_linter(self):
        world = fake_world.World()
        peer = conformance.Peer(world.dut)
        benchkit.boot_ready(peer)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "boot.trace"
            benchkit.write_trace(path, peer.recording, io.StringIO())
            self.assertEqual(session.check(session.from_log(path.read_text())), [])

    def test_a_trace_never_overwrites_an_earlier_one(self):
        world = fake_world.World()
        peer = conformance.Peer(world.dut)
        benchkit.boot_ready(peer)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t6.trace"
            said = io.StringIO()
            names = [benchkit.write_trace(path, peer.recording, said).name for _ in range(3)]
            self.assertEqual(names, ["t6.trace", "t6-2.trace", "t6-3.trace"])
            self.assertEqual(said.getvalue().count("trace written to"), 3)
            self.assertIn("t6-3.trace", said.getvalue())
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), sorted(names))
            (Path(tmp) / "t6-2.trace").unlink()
            self.assertEqual(benchkit.free_trace_path(path).name, "t6-2.trace", "the first free name")


class Arguments(unittest.TestCase):
    def _parse(self, *argv):
        parser = argparse.ArgumentParser()
        benchkit.add_link_arguments(parser)
        return parser.parse_args(argv)

    def test_a_port_or_a_program_is_required_and_exclusive(self):
        args = self._parse("--port", "/dev/ttyACM0", "--trace", "t.trace")
        self.assertEqual((args.port, args.exec_argv, args.baud, args.trace), ("/dev/ttyACM0", None, 1_000_000, Path("t.trace")))
        self.assertEqual(self._parse("--no-reset", "--exec", "sim", "-x").exec_argv, ["sim", "-x"], "everything after --exec is the program's")
        for argv in ((), ("--port", "p", "--exec", "sim")):
            with self.assertRaises(SystemExit), unittest.mock.patch("sys.stderr"):
                self._parse(*argv)


class Boot(unittest.TestCase):
    def test_a_reset_returns_the_ready_it_caused(self):
        world = fake_world.World()
        ready = benchkit.boot_ready(conformance.Peer(world.dut))
        self.assertEqual(conformance._reset_cause(ready), "soft")
        self.assertIn("reset cause soft", benchkit.describe_ready(ready))
        self.assertEqual(benchkit.radio_of(ready)["radio"], 0)

    def test_hello_without_a_reset_returns_the_answer(self):
        world = fake_world.World()
        ready = benchkit.boot_ready(conformance.Peer(world.dut), reset=False)
        self.assertNotEqual(ready.fields["cmd_seq"], 0, "the answer to hello, not a boot")

    def test_a_silent_co_processor_is_a_bench_error_naming_the_wait(self):
        class Silent(conformance.Link):
            settle_s, time = 0.0, 0.0

            def now(self):
                return self.time

            def write(self, data):
                pass

            def read(self, timeout_s):
                self.time += timeout_s
                return b""
        with self.assertRaisesRegex(benchkit.BenchError, "no ready within 5 s of the reset"):
            benchkit.boot_ready(conformance.Peer(Silent()), timeout_s=5.0)

    def test_a_ready_that_is_not_the_resets_is_a_bench_error_naming_the_cause(self):
        class NeverResets(fake_world.FakeCoproc):
            def handle(self, msg, seq, f):
                if msg == "soft_reset":
                    self.emit("ready", stub_coproc.sim_ready("watchdog"))
                else:
                    super().handle(msg, seq, f)
        world = fake_world.World()
        world.dut = NeverResets(world, "device", epoch_us=0)
        with self.assertRaisesRegex(benchkit.BenchError, "reset_cause watchdog, not soft"):
            benchkit.boot_ready(conformance.Peer(world.dut))

    def test_a_ready_without_an_802154_radio_is_a_bench_error(self):
        ready = conformance.Message("ready", 0, {"info": [{"id": "radio", "value": {"profiles": {"gfsk_raw": True}}}]}, 0.0)
        with self.assertRaisesRegex(benchkit.BenchError, "no radio offers ieee802154_oqpsk_250k"):
            benchkit.radio_of(ready)


class Version(unittest.TestCase):
    def _ready(self, major: int, minor: int) -> conformance.Message:
        return conformance.Message("ready", 0, {"proto_major": major, "proto_minor": minor}, 0.0)

    def test_the_package_accepts_its_own_version_and_refuses_others_naming_both(self):
        benchkit.check_version(self._ready(bridle.PROTO_MAJOR, bridle.PROTO_MINOR))
        for theirs in ((bridle.PROTO_MAJOR, bridle.PROTO_MINOR + 1), (bridle.PROTO_MAJOR + 1, 0)):
            with self.subTest(theirs), self.assertRaisesRegex(
                    benchkit.BenchError, rf"speaks protocol {theirs[0]}\.{theirs[1]}, this tool {bridle.PROTO_VERSION}"):
                benchkit.check_version(self._ready(*theirs))

    def test_boot_refuses_a_co_processor_of_another_version(self):
        class Other(fake_world.FakeCoproc):
            def emit(self, msg, fields):
                if msg == "ready":
                    fields = {**fields, "proto_minor": bridle.PROTO_MINOR + 1}
                super().emit(msg, fields)
        world = fake_world.World()
        world.dut = Other(world, "device", epoch_us=0)
        with self.assertRaisesRegex(benchkit.BenchError, "this tool"):
            benchkit.boot_ready(conformance.Peer(world.dut))


class KeepAlive(unittest.TestCase):
    """A long listen sends a command before the 30 s that would let another host take the board (spec §2.1, §7)."""

    def _peer(self) -> tuple[conformance.Peer, fake_world.World]:
        world = fake_world.World()
        peer = conformance.Peer(world.dut)
        benchkit.boot_ready(peer)
        return peer, world

    def test_nothing_is_sent_while_commands_are_recent(self):
        peer, _ = self._peer()
        self.assertFalse(benchkit.keep_alive(peer))

    def test_a_get_stats_goes_out_once_the_interval_has_passed_and_then_not_again(self):
        peer, world = self._peer()
        peer.last_command_at -= benchkit.KEEP_ALIVE_S + 1
        self.assertTrue(benchkit.keep_alive(peer))
        self.assertFalse(benchkit.keep_alive(peer))
        self.assertEqual(world.dut.received[-1][0], "get_stats")

    def test_the_interval_stays_inside_the_limit_of_the_spec(self):
        self.assertLess(benchkit.KEEP_ALIVE_S, 30.0)

    def test_a_peer_that_never_sent_anything_sends_one(self):
        world = fake_world.World()
        self.assertTrue(benchkit.keep_alive(conformance.Peer(world.dut)))


class SetUp(unittest.TestCase):
    def test_the_radio_gets_the_io_profile_with_the_sfd_asked_for_and_listens(self):
        world = fake_world.World()
        peer = conformance.Peer(world.dut)
        radio = benchkit.radio_of(benchkit.boot_ready(peer))
        benchkit.set_up(peer, radio, 0x56, bridle.CH20, listen=True, event_mask=EVENT_MASK)
        peer.drain()
        self.assertEqual((world.dut.sfd, world.dut.freq, world.dut.listening), (0x56, bridle.CH20, True))
        self.assertEqual(world.dut.event_mask, {"frame_start", "crc_error_rx"})

    def test_without_listen_no_rx_on_is_sent(self):
        world = fake_world.World()
        peer = conformance.Peer(world.dut)
        radio = benchkit.radio_of(benchkit.boot_ready(peer))
        benchkit.set_up(peer, radio, 0x56, bridle.CH25, listen=False, event_mask={})
        self.assertFalse(world.dut.listening)
        self.assertNotIn("rx_on", [name for name, _ in world.dut.received])

    def test_a_refused_set_params_is_a_bench_error(self):
        class Refuses(fake_world.FakeCoproc):
            def _set_params(self, seq, f):
                self.emit("error", {"cmd_seq": seq, "code": "param_range", "detail": 0})
        world = fake_world.World()
        world.dut = Refuses(world, "device", epoch_us=0)
        peer = conformance.Peer(world.dut)
        radio = benchkit.radio_of(benchkit.boot_ready(peer))
        with self.assertRaisesRegex(benchkit.BenchError, "set_params refused"):
            benchkit.set_up(peer, radio, 0x56, bridle.CH20, listen=True, event_mask={})

    def test_a_refused_rx_on_is_a_bench_error_naming_the_code(self):
        errors = [conformance.Message("error", 1, {"code": "param_range", "detail": 7}, 0.0)]
        with self.assertRaisesRegex(benchkit.BenchError, r"rx_on refused: param_range \(detail 7\)"):
            benchkit.refuse_on_error("rx_on", errors)
        benchkit.refuse_on_error("rx_on", [])  # no error: nothing raised


if __name__ == "__main__":
    unittest.main()
