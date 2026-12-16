"""The conformance runner: its check registry, its link layer, its report and its scenario matching.

The co-processor on the other end is bridle/testing/stub_coproc.py, a scripted stand-in over a pipe. It
proves the runner, not a firmware: a run against it must pass, and each of its injected bugs must
make the check that looks for it fail. In its lockstep form (`--sim`) it is also a small simulator
with an 802.15.4 air, which the air-side checks and every scenario run against.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import yaml

from bridle import air
from bridle import bridle
from bridle import conformance
from bridle.testing import stub_coproc

STUB = [sys.executable, "-m", "bridle.testing.stub_coproc"]
FAST_SCENARIOS = ["liveness_stats_reply"]  # boot_handshake alone runs 6 s of real time


def _run(*bug: str, checks=None) -> dict[str, conformance.Result]:
    link = conformance.ProcessLink(STUB + (["--bug", *bug] if bug else []))
    try:
        results = conformance.run(conformance.Peer(link), checks, FAST_SCENARIOS)
    finally:
        link.close()
    return {r.name: r for r in results}


def _sim(*bug: str, checks=None, scenarios=None, attempts: int = 1,
         loader_links: str | None = None) -> dict[str, conformance.Result]:
    """A run against the stub as a lockstep simulator: every air-side check and scenario. `attempts` is the number of
    tries a carrier check gets (the simulated carrier has no gaps, so 1; a reference radio's strobe has some, so 3).
    `loader_links` is the stub's `--loader-links`; the runner is on link 0, the UART-like one."""
    session = air.SimSession(STUB + (["--bug", *bug] if bug else []) + (["--loader-links", loader_links] if loader_links else []))
    try:
        driver = air.SimAirDriver(session)
        driver.carrier_attempts = attempts
        results = conformance.run(conformance.Peer(conformance.SimLink(session, 0)), checks, scenarios, 0.0,
                                  driver, conformance.Peer(conformance.SimLink(session, 1)))
    finally:
        session.close()
    return {r.name: r for r in results}


class FakeProcess:
    """What `subprocess.run` returns."""

    def __init__(self, returncode: int = 0, stderr: str = "", stdout: str = ""):
        self.returncode, self.stderr, self.stdout = returncode, stderr, stdout


class CarrierHookCommand(unittest.TestCase):
    """The external transmitter of `--ref-cmd` (SPECIFICATION.md §11): the runner appends the frequency and start or stop."""

    def test_the_runner_appends_the_frequency_and_the_action(self):
        calls = []
        hook = conformance.CarrierHook(["any-tool", "--flag"], run=lambda argv, **_: calls.append(argv) or FakeProcess())
        hook.start(868_950_000)
        hook.stop()
        hook.stop()  # nothing is on the air: no call
        self.assertEqual(calls, [["any-tool", "--flag", "868950000", "start"], ["any-tool", "--flag", "868950000", "stop"]])

    def test_a_new_carrier_stops_the_old_one_first(self):
        calls = []
        hook = conformance.CarrierHook(["t"], run=lambda argv, **_: calls.append(argv[1:]) or FakeProcess())
        hook.start(1)
        hook.start(2)
        self.assertEqual(calls, [["1", "start"], ["1", "stop"], ["2", "start"]])

    def test_a_failing_or_missing_command_skips_the_check(self):
        failing = conformance.CarrierHook(["t"], run=lambda argv, **_: FakeProcess(3, "no transmitter"))
        with self.assertRaisesRegex(conformance.Skip, r"failed for `start 5` \(exit 3\): no transmitter"):
            failing.start(5)

        def missing(argv, **_):
            raise FileNotFoundError(argv[0])
        with self.assertRaisesRegex(conformance.Skip, "could not be run"):
            conformance.CarrierHook(["nothing"], run=missing).start(5)

    def test_a_real_command_is_called_with_the_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "calls.txt"
            hook = conformance.CarrierHook([sys.executable, "-c", "import sys; open(sys.argv[1], 'a').write(' '.join(sys.argv[2:]) + '\\n')",
                                            str(log)])
            hook.start(2_440_000_000)
            hook.stop()
            self.assertEqual(log.read_text().split("\n")[:2], ["2440000000 start", "2440000000 stop"])

    def test_the_external_driver_gives_a_carrier_and_nothing_else(self):
        started = []
        hook = conformance.CarrierHook(["t"], run=lambda argv, **_: started.append(argv[1:]) or FakeProcess())
        driver = conformance.ExternalAirDriver(hook, clock=lambda: 10.0, sleep=lambda s: None)
        self.assertEqual(driver.carrier(2_440_000_000, -50, 20_000), 10_000_000 + 20_000)
        self.assertEqual(started, [["2440000000", "start"]])
        with self.assertRaises(conformance.Skip):
            driver.send(2_440_000_000, b"")
        with self.assertRaises(conformance.Skip):
            driver.gfsk_transmissions()
        for check, what in ((conformance.check_f2, "receives"), (conformance.check_f4, "sends")):
            with self.subTest(check.__name__), \
                    self.assertRaisesRegex(conformance.AirLimit, f"no reference radio that {what} gfsk_raw"):
                check(conformance.Bench(None, driver, hook=hook))


class CarrierLeftOn(unittest.TestCase):
    """A check that ends early with the external carrier on: the runner stops it before the next check."""

    def test_the_runner_stops_a_carrier_a_failing_check_left_on(self):
        calls = []
        hook = conformance.CarrierHook(["t"], run=lambda argv, **_: calls.append(argv[1:]) or FakeProcess())

        def leaves_it_on(bench):
            bench.hook.start(5)
            raise conformance.CheckFailed("no reading")

        with unittest.mock.patch.object(conformance, "_offer", return_value=conformance.Offer()), \
                unittest.mock.patch.dict(conformance.AIR_CHECKS, {"Q10": leaves_it_on}):
            results = conformance.run(object(), ["Q10"], [], 0.0, air.AirDriver(), hook=hook)
        self.assertEqual(calls, [["5", "start"], ["5", "stop"]])
        self.assertEqual(results[0].status, "FAIL")

    def test_a_failing_stop_keeps_the_result_and_says_so(self):
        def run(argv, **_):
            return FakeProcess(1, "stuck") if argv[-1] == "stop" else FakeProcess()
        hook = conformance.CarrierHook(["t"], run=run)

        def passes_with_it_on(bench):
            bench.hook.start(5)
            return "fine"

        with unittest.mock.patch.object(conformance, "_offer", return_value=conformance.Offer()), \
                unittest.mock.patch.dict(conformance.AIR_CHECKS, {"Q10": passes_with_it_on}):
            results = conformance.run(object(), ["Q10"], [], 0.0, air.AirDriver(), hook=hook)
        self.assertEqual(results[0].status, "PASS")
        self.assertIn("failed for `stop 5`", results[0].detail)


class NoGfskAir(air.SimAirDriver):
    """A simulator whose reference radio cannot send `gfsk_raw`, as a real 802.15.4 reference board."""

    sends_gfsk = False

    def send_gfsk(self, *args, **kwargs):
        raise conformance.AirLimit("this reference radio has an 802.15.4 radio")


class SimHook:
    """A stand-in for the external transmitter that puts a `gfsk_raw` carrier onto the simulated air, one that lasts
    through all five readings of a case and ends when it is stopped, as a transmitter that runs until it is stopped does."""

    def __init__(self, driver: air.SimAirDriver):
        self.driver, self.started, self.stopped = driver, [], 0

    def start(self, freq_hz: int) -> None:
        self.started.append(freq_hz)
        self.driver.carrier_end = air.SimAirDriver.send_gfsk(
            self.driver, freq_hz, preamble_bytes=2000, sync=b"", payload=b"", bitrate_bps=38_400, level_dbm=-78)[2]

    def stop(self) -> None:
        self.stopped += 1
        if self.started:
            self.driver.session.request(f"air_cut {self.started[-1]}")  # the carrier ends at `stop`, as the hook contract says


class ExternalTransmitterRunsF10(unittest.TestCase):
    def _run(self, hook: bool) -> tuple[dict[str, conformance.Result], SimHook]:
        session = air.SimSession(STUB)
        try:
            driver = NoGfskAir(session)
            transmitter = SimHook(driver)
            results = conformance.run(conformance.Peer(conformance.SimLink(session, 0)), ["F10"], [], 0.0, driver,
                                      conformance.Peer(conformance.SimLink(session, 1)),
                                      hook=transmitter if hook else None)
        finally:
            session.close()
        return {r.name: r for r in results}, transmitter

    def test_with_the_hook_f10_runs_and_passes(self):
        results, hook = self._run(True)
        self.assertEqual(results["F10"].status, "PASS", str(results["F10"]))
        self.assertGreaterEqual(len(hook.started), 4)  # a carrier for each case of the check
        self.assertGreaterEqual(hook.stopped, 4)

    def test_the_stand_ins_carrier_ends_at_stop(self):
        # SPECIFICATION.md §11: the carrier stays until the `stop`, not past it, so a reading 1 ms after the `stop` is quiet.
        session = air.SimSession(STUB)
        self.addCleanup(session.close)
        driver = NoGfskAir(session)
        bench = conformance.Bench(conformance.Peer(conformance.SimLink(session, 0)), driver)
        radio = conformance._boot_gfsk(bench)
        hook = SimHook(driver)
        hook.start(radio.freq_hz)
        driver.sleep_us(50_000)
        during = conformance._get_rssi(bench, radio)[0]
        hook.stop()
        driver.sleep_us(1_000)
        after = conformance._get_rssi(bench, radio)[0]
        self.assertGreaterEqual(during, conformance.F8_THRESHOLD_DBM)
        self.assertLess(after, conformance.F8_THRESHOLD_DBM)
        self.assertGreater(driver.carrier_end, driver.now_us(), "the frame alone would still be on the air")

    def test_without_it_f10_is_skipped_never_passed(self):
        results, _ = self._run(False)
        self.assertEqual(results["F10"].status, "SKIP", str(results["F10"]))
        self.assertIn("--ref-cmd", results["F10"].detail)


class NoSfdCarrierAir(air.SimAirDriver):
    """An external transmitter's carrier on the simulated air: energy that no 802.15.4 receiver takes for a frame (its
    SFD is not the radio's)."""

    carrier_is_receivable = False

    def carrier(self, freq_hz, level_dbm, duration_us):
        start, end = self.now_us(), self.now_us() + duration_us
        while start < end:
            _, _, start = self.send(freq_hz, bytes(125), at_us=start, level_dbm=level_dbm, sfd=air.IO_SFD ^ 0xFF)
        return start


class ForcedCaseWithoutAReception(unittest.TestCase):
    def _run(self, receivable: bool) -> conformance.Result:
        session = air.SimSession(STUB)
        self.addCleanup(session.close)
        driver = NoSfdCarrierAir(session)
        driver.carrier_is_receivable = receivable
        return {r.name: r for r in conformance.run(
            conformance.Peer(conformance.SimLink(session, 0)), ["Q10"], [], 0.0, driver,
            conformance.Peer(conformance.SimLink(session, 1)))}["Q10"]

    def test_an_external_carrier_with_no_frame_leaves_the_forced_case_unjudged_and_says_so(self):
        result = self._run(False)
        self.assertEqual(result.status, "SKIP", str(result))  # a part not judged is not passed (ADR 0012)
        self.assertTrue(result.detail.startswith("a forced rx_on during a reception was not judged (no rx_start on the external carrier"), result.detail)
        self.assertIn("the carrier read at", result.detail)  # the cases that were observed and held are in the line

    def test_a_reference_carrier_the_radio_does_not_report_fails_the_forced_case(self):
        result = self._run(True)
        self.assertEqual(result.status, "FAIL", str(result))
        self.assertIn("did not report the carrier with `rx_start`", result.detail)


class NoGfskReceiver(NoGfskAir):
    """A reference radio that neither sends nor receives `gfsk_raw`, as a real 802.15.4 reference board."""

    hears_gfsk = False

    def gfsk_transmissions(self, since_us=0.0):
        raise conformance.AirLimit("this reference radio has an 802.15.4 radio")


class SimWatcher:
    """A stand-in for the external watcher's command (SPECIFICATION.md §11): what `subprocess.run` returns for it. It reports
    the co-processor's frames with a sync word from the simulated air, as a watcher that listens on the frequency
    does, and a report per `mode`: `ok`, `silent` (a well-formed report of nothing), `nothing` (no output at all),
    `fails` (exit 2), `times-out`, `garbled`, `short` (announces one more than it lists), `extra` (a foreign transmission in the quiet-channel window), `ghost` (reports one
    transmission more than the air has, at its first `stop`: a port that transmits while it says busy), `late` (times
    far outside the window)."""

    def __init__(self, driver: air.SimAirDriver, mode: str = "ok"):
        self.driver, self.mode, self.calls, self.begun = driver, mode, [], 0.0

    def __call__(self, argv, **_):
        freq, action = argv[-2:]
        self.calls.append((int(freq), action))
        if action == "start":
            self.begun = self.driver.now_us()
            return FakeProcess()
        frames = [f for f in air.SimAirDriver.gfsk_transmissions(self.driver, self.begun) if f.sync]
        seen = [{"t_s": (f.start_us - self.begun) / 1e6, "level_dbm": -61.5} for f in frames]
        if self.mode == "ghost" and len([c for c in self.calls if c[1] == "stop"]) == 1:
            seen.append({"t_s": 0.1, "level_dbm": -70})
        if self.mode == "extra" and len([c for c in self.calls if c[1] == "stop"]) == 2:
            seen.append({"t_s": 0.2, "level_dbm": -80})  # a foreign transmission in the quiet-channel window
        if self.mode == "late":
            seen = [{**item, "t_s": item["t_s"] + 5000.0} for item in seen]
        if self.mode == "silent":
            seen = []
        count = len(seen) + (1 if self.mode == "short" else 0)
        text = "".join(json.dumps(item) + "\n" for item in seen) + json.dumps({"transmissions": count}) + "\n"
        if self.mode == "nothing":
            return FakeProcess()
        if self.mode == "fails":
            return FakeProcess(2, "no receiver")
        if self.mode == "times-out":
            raise subprocess.TimeoutExpired(argv, 30)
        return FakeProcess(stdout="not json\n" + text if self.mode == "garbled" else text)


class ExternalWatcherRunsF8(unittest.TestCase):
    """F8 on a bench without a reference radio that receives `gfsk_raw`: the carrier from an external transmitter, the
    air watched by an external watcher. Not observed is never a pass."""

    INTO = "the port transmitted into the carrier, which has no gaps"

    def _run(self, mode: str | None = "ok", *bug: str, attempts: int = 3, driver_class=NoGfskReceiver):
        session = air.SimSession(STUB + (["--bug", *bug] if bug else []))
        try:
            driver = driver_class(session)
            driver.carrier_attempts = attempts
            process = SimWatcher(driver, mode or "ok")
            watcher = conformance.WatchHook(["w"], run=process, clock=lambda: driver.now_us() / 1e6) if mode else None
            results = conformance.run(conformance.Peer(conformance.SimLink(session, 0)), ["F8"], [], 0.0, driver,
                                      conformance.Peer(conformance.SimLink(session, 1)), hook=SimHook(driver),
                                      watcher=watcher)
        finally:
            session.close()
        return {r.name: r for r in results}["F8"], process

    def test_a_correct_port_and_a_correct_watcher_pass_and_the_result_says_what_was_not_measured(self):
        result, process = self._run()
        self.assertEqual(result.status, "PASS", str(result))
        self.assertIn("the watcher saw no transmission of the port while it was busy", result.detail)
        self.assertIn("quiet channel sent, the watcher saw 1 (at -61.5 dBm)", result.detail)
        self.assertIn("the start latency on the air is not measured", result.detail)
        self.assertNotIn("not judged", result.detail)
        self.assertIn("case carrier on freq_hz: 1 attempt", result.detail)
        self.assertEqual([action for _, action in process.calls], ["start", "stop", "start", "stop"])

    def test_a_port_that_transmits_into_the_carrier_fails_and_lists_its_attempts(self):
        result, process = self._run("ok", "gfsk-cca-ignored")
        self.assertEqual(result.status, "FAIL", str(result))
        self.assertEqual(process.calls[-1][1], "stop", "a check that ended early leaves no watcher listening")
        self.assertIn(f"case carrier on freq_hz: 3 attempts (attempt 1: {self.INTO}; attempt 2: {self.INTO})", result.detail)

    def test_a_retry_the_tx_done_explains_is_not_a_transmission_on_a_busy_channel(self):
        result, _ = self._run("ok", "cca-miss-once")
        self.assertEqual(result.status, "PASS", str(result))
        self.assertIn(f"case carrier on freq_hz: 2 attempts (attempt 1: {self.INTO})", result.detail)

    def test_a_transmission_the_port_did_not_report_while_busy_fails(self):
        result, _ = self._run("ghost")
        self.assertEqual(result.status, "FAIL", str(result))
        self.assertIn("the watcher saw 1 transmissions, 0 of them explained by retries", result.detail)
        self.assertIn("case carrier on freq_hz: 1 attempt", result.detail)

    def test_a_watcher_that_saw_nothing_where_the_port_sent_a_frame_fails(self):
        result, _ = self._run("silent")
        self.assertEqual(result.status, "FAIL", str(result))
        self.assertIn("the watcher saw 0 transmissions, expected 1", result.detail)

    def test_a_port_that_sends_twice_on_the_quiet_channel_fails(self):
        result, _ = self._run("ok", "gfsk-sends-twice")
        self.assertEqual(result.status, "FAIL", str(result))
        self.assertIn("the watcher saw 2 transmissions, expected 1", result.detail)

    def test_a_port_that_says_tx_done_and_sends_nothing_fails(self):
        result, _ = self._run("ok", "gfsk-sends-nothing")
        self.assertEqual(result.status, "FAIL", str(result))
        self.assertIn("the watcher saw 0 transmissions, expected 1", result.detail)

    def test_a_foreign_transmission_on_the_quiet_channel_fails_the_run(self):
        result, _ = self._run("extra")
        self.assertEqual(result.status, "FAIL", str(result))
        self.assertIn("the watcher saw 2 transmissions, expected 1", result.detail)

    def test_a_transmission_far_outside_the_window_is_not_counted(self):
        result, _ = self._run("late")
        self.assertEqual(result.status, "FAIL", str(result))
        self.assertIn("the watcher saw 0 transmissions, expected 1", result.detail)

    def test_a_watcher_that_did_not_observe_never_lets_the_check_pass(self):
        for mode, why in (("nothing", "no report"), ("fails", "failed for `stop"), ("times-out", "could not be run"),
                          ("garbled", "not JSON"), ("short", "lists 0 transmissions and announces 1")):
            with self.subTest(mode):
                result, _ = self._run(mode)
                self.assertEqual(result.status, "SKIP", str(result))
                self.assertIn(why, result.detail)
                self.assertIn("were not observed", result.detail)

    def test_without_a_watcher_f8_is_skipped_never_passed(self):
        result, _ = self._run(None)
        self.assertEqual(result.status, "SKIP", str(result))

    def test_a_reference_radio_that_receives_gfsk_raw_is_used_and_the_watcher_is_not_called(self):
        result, process = self._run("ok", driver_class=NoGfskAir)
        self.assertEqual(result.status, "PASS", str(result))
        self.assertEqual(process.calls, [])
        self.assertNotIn("the watcher saw", result.detail)


class Ieee154OnlyReference(NoGfskReceiver):
    """The bench of `--ref-port` with an 802.15.4-only reference radio: it cannot tie its clock to the port on a
    `gfsk_raw` frequency, and refuses the frame it would try with `out_of_range`."""

    def sync(self, peer, radio, freq_hz):
        raise conformance.AirLimit("the reference radio refused a tx: out_of_range 0")


class Ieee154ReferenceWithExternalHooks(unittest.TestCase):
    """`--ref-port` (802.15.4 only) together with `--ref-cmd` and `--watch-cmd`: a `gfsk_raw` frame goes only to a
    reference radio that has `gfsk_raw`; the checks that can use the external hooks do, the others skip for the true
    reason."""

    @classmethod
    def setUpClass(cls):
        session = air.SimSession(STUB)
        try:
            driver = Ieee154OnlyReference(session)
            hook = SimHook(driver)
            watcher = conformance.WatchHook(["w"], run=SimWatcher(driver), clock=lambda: driver.now_us() / 1e6)
            cls.results = {r.name: r for r in conformance.run(
                conformance.Peer(conformance.SimLink(session, 0)), ["F2", "F3", "F4", "F5", "F7", "F8", "F10"], [], 0.0,
                driver, conformance.Peer(conformance.SimLink(session, 1)), hook=hook, watcher=watcher)}
        finally:
            session.close()

    def test_f8_and_f10_run_through_the_external_transmitter_and_watcher(self):
        for name in ("F8", "F10"):
            self.assertEqual(self.results[name].status, "PASS", str(self.results[name]))

    def test_the_checks_that_need_the_reference_radio_to_send_or_hear_gfsk_skip_with_the_true_reason(self):
        for name, what in (("F2", "receives"), ("F3", "receives"), ("F4", "sends"), ("F5", "sends"), ("F7", "sends")):
            with self.subTest(name):
                self.assertEqual(self.results[name].status, "SKIP", str(self.results[name]))
                self.assertIn(f"no reference radio that {what} gfsk_raw", self.results[name].detail)
                self.assertNotIn("out_of_range", self.results[name].detail)


class WatchHookCommand(unittest.TestCase):
    """The external watcher of `--watch-cmd` (SPECIFICATION.md §11): its command line, its report, its window."""

    @staticmethod
    def _hook(stdout: str, calls=None, clock=None):
        def run(argv, **_):
            if calls is not None:
                calls.append(argv)
            return FakeProcess(stdout=stdout if argv[-1] == "stop" else "")
        return conformance.WatchHook(["any-tool", "--flag"], run=run, **({"clock": clock} if clock else {}))

    def test_the_runner_appends_the_frequency_and_the_action_and_reads_the_report(self):
        calls = []
        hook = self._hook('{"t_s": 0.4, "level_dbm": -61.5}\n\n{"transmissions": 1}\n', calls)
        hook.start(868_950_000)
        self.assertEqual(hook.stop(), [conformance.Sighting(0.4, -61.5)])
        self.assertEqual(calls, [["any-tool", "--flag", "868950000", "start"], ["any-tool", "--flag", "868950000", "stop"]])

    def test_an_empty_but_complete_report_is_a_watcher_that_saw_nothing(self):
        hook = self._hook('{"transmissions": 0}\n')
        hook.start(1)
        self.assertEqual(hook.stop(), [])

    def test_an_unusable_report_skips_and_never_reads_as_nothing_seen(self):
        for text in ("", "\n", '{"t_s": 1, "level_dbm": -50}\n', '{"t_s": "1", "level_dbm": -50}\n{"transmissions": 1}\n',
                     '{"t_s": 1}\n{"transmissions": 1}\n', '{"transmissions": 0}\n{"t_s": 1, "level_dbm": -50}\n',
                     '{"transmissions": true}\n', '{"t_s": 1, "level_dbm": -50}\n{"transmissions": true}\n',
                     '{"transmissions": 1}\n{"t_s": 1, "level_dbm": -50}\n', '{"t_s": NaN, "level_dbm": -50}\n{"transmissions": 1}\n',
                     '{"t_s": 1, "level_dbm": Infinity}\n{"transmissions": 1}\n', '[1]\n', '{"t_s": 1, "level_dbm": -50}\n{"transmissions": 2}\n'):
            with self.subTest(text), self.assertRaises(conformance.Skip):
                hook = self._hook(text)
                hook.start(1)
                hook.stop()

    def test_only_sightings_within_the_window_widened_by_the_tolerance_count(self):
        now = [100.0]
        hook = self._hook("".join(f'{{"t_s": {t}, "level_dbm": -50}}\n' for t in (-2.0, -0.9, 0.0, 10.9, 11.1))
                          + '{"transmissions": 5}\n', clock=lambda: now[0])
        hook.start(1)
        now[0] = 110.0
        self.assertEqual([s.t_s for s in hook.stop()], [-0.9, 0.0, 10.9])

    def test_the_window_ends_when_the_runner_calls_stop_not_when_stop_returns(self):
        now = [100.0]

        def run(argv, **_):
            if argv[-1] == "stop":
                now[0] += 20.0  # a slow stop: what it reports after the call is not in the window
                return FakeProcess(stdout='{"t_s": 10.5, "level_dbm": -50}\n{"t_s": 12.0, "level_dbm": -50}\n'
                                          '{"transmissions": 2}\n')
            return FakeProcess()
        hook = conformance.WatchHook(["w"], run=run, clock=lambda: now[0])
        hook.start(1)
        now[0] = 110.0
        self.assertEqual([s.t_s for s in hook.stop()], [10.5])

    def test_a_new_start_stops_the_old_watcher_first_and_drops_its_report(self):
        calls = []
        hook = self._hook('{"transmissions": 0}\n', calls)
        hook.start(1)
        hook.start(2)
        self.assertEqual([c[-2:] for c in calls], [["1", "start"], ["1", "stop"], ["2", "start"]])


class Registry(unittest.TestCase):
    def test_every_listed_check_is_run_or_skipped_for_a_reason(self):
        listed = set(conformance.listed_checks())
        tables = [conformance.LINK_CHECKS, conformance.AIR_CHECKS, conformance.OFFLINE_CHECKS,
                  conformance.SCENARIO_CHECKS]
        known = set().union(*tables)
        self.assertEqual(known, listed)
        self.assertEqual(sum(len(t) for t in tables), len(known), "a check is in two tables")

    def test_every_scenario_check_is_covered_by_a_scenario(self):
        covered = {c for sc in conformance.yaml.safe_load(conformance.data_path("scenarios.yaml").read_text())["scenarios"]
                   for c in sc["covers"]}
        self.assertLessEqual(conformance.SCENARIO_CHECKS, covered)

    def test_offline_runs_the_codec_check_only(self):
        results = {r.name: r for r in conformance.run(None)}
        self.assertEqual(results["C6"].status, "PASS")
        self.assertEqual({r.status for n, r in results.items() if n != "C6"}, {"SKIP"})


class AgainstTheStub(unittest.TestCase):
    def test_a_conforming_stub_passes(self):
        results = _run()
        for check in ("C1", "C3", "C5", "C6", "C9", "C11", "C12", "F1", "scenario liveness_stats_reply"):
            self.assertEqual(results[check].status, "PASS", str(results[check]))
        self.assertEqual(results["L1"].status, "SKIP")  # the stub has no loader entry
        self.assertNotIn("FAIL", {r.status for r in results.values()})

    def test_a_sender_without_the_leading_delimiter_fails_c12_and_one_with_it_passes(self):
        passing = _run(checks=["C12"])["C12"]
        self.assertEqual(passing.status, "PASS", str(passing))
        failing = _run("no-leading-delimiter", checks=["C12"])["C12"]
        self.assertEqual(failing.status, "FAIL", str(failing))
        self.assertIn("without a 0x00 in front", failing.detail)

    def test_a_noise_byte_before_a_command_costs_one_link_error_and_the_command_is_answered(self):
        link = conformance.ProcessLink(STUB)
        try:
            peer = conformance.Peer(link)
            peer.drain()
            before = conformance._link_errors(peer)
            peer.send_raw(b"\x02")
            reply, _ = peer.request("hello", {}, "ready")
            self.assertIsNotNone(reply, "the hello after the noise byte is answered")
            self.assertEqual(conformance._link_errors(peer), before + 1)
        finally:
            link.close()

    def test_empty_frames_are_counted_nowhere_and_are_not_answered(self):
        link = conformance.ProcessLink(STUB)
        try:
            peer = conformance.Peer(link)
            peer.drain()
            before = conformance._link_errors(peer)
            peer.send_raw(b"\x00" * 5)
            peer.drain()
            self.assertEqual(peer.take(), [], "an empty frame is no frame and gets no reply")
            self.assertEqual(conformance._link_errors(peer), before)
        finally:
            link.close()

    def test_an_application_that_takes_the_update_messages_fails_c11(self):
        results = _run("app-takes-update-messages", checks=["C11"])
        self.assertEqual(results["C11"].status, "FAIL", str(results["C11"]))

    def test_each_bug_fails_its_check(self):
        cases = {"no-link-err": "C3", "set-params-partial": "C5",
                 "extra-log": "scenario liveness_stats_reply", "lax-errors": "C9", "ignore-magic": "C9",
                 "no-ack-for-idle": "C9"}
        for bug, check in cases.items():
            with self.subTest(bug):
                results = _run(bug, checks=["C3", "C5", "C9"])
                self.assertEqual({n for n, r in results.items() if r.status == "FAIL"}, {check})


class Lockstep(unittest.TestCase):
    """The air-side checks and every scenario against the stub as a lockstep simulator."""

    @classmethod
    def setUpClass(cls):
        cls.good = _sim()

    def test_a_conforming_simulator_passes_everything_that_applies(self):
        air_side = set(conformance.AIR_CHECKS) | conformance.SCENARIO_CHECKS
        for check in sorted(air_side | {"C1", "C3", "C5", "C6", "C9", "C11", "C12", "L1"}):
            self.assertEqual(self.good[check].status, "PASS", str(self.good[check]))
        scenarios = [r for n, r in self.good.items() if n.startswith("scenario ")]
        for result in scenarios:
            self.assertIn(result.status, ("PASS", "SKIP"), str(result))
        self.assertEqual({r.name for r in scenarios if r.status == "SKIP"}, set())

    def test_nothing_is_skipped_on_a_dual_band_simulator(self):
        self.assertEqual({n for n, r in self.good.items() if r.status == "SKIP"}, set())

    def test_each_air_bug_fails_the_check_that_looks_for_it(self):
        cases = {"sfd-ignored": "Q1", "crc-always-ok": "Q2", "tx-bad-fcs": "Q3", "strobe-drift": "Q4",
                 "slow-turnaround": "Q5", "retune-cuts-frame": "Q6", "late-rx": "C2", "overflow-silent": "C4", "replies-take-no-slot": "C4",
                 "scan-no-hold": "Q7", "both-links": "C7", "cca-ignored": "Q8", "logs-first": "C8",
                 "param-during-tx": "C9", "late-strobe-accepted": "C9", "strobe-gap-ignored": "C9",
                 "gfsk-sync-wrong": "F2", "gfsk-short-preamble": "F3", "gfsk-rx-len": "F4", "gfsk-no-timeout": "F5",
                 "gfsk-retune-cuts-frame": "F6", "gfsk-scan-hops-in-preamble": "F7", "gfsk-cca-ignored": "F8",
                 "gfsk-sends-twice": "F8", "gfsk-sends-nothing": "F8",
                 "both-radios-active": "C10", "ack-after-retune": "Q6", "gfsk-slow-turnaround": "F9",
                 "no-ack-for-idle": "C9", "retune-keeps-first": "Q6", "cancel-ignored": "Q6", "tx-defers-ack": "Q6",
                 "tx-drops-commands": "Q6", "slow-listen": "Q6", "gfsk-slow-listen": "F6",
                 "no-release-on-close": "C7", "takeover-by-any": "C7", "takeover-keeps-radios": "C7",
                 "no-expiry": "C7", "rssi-cached": "Q10", "rssi-no-reading": "Q10", "rssi-not-held": "Q10",
                 "refused-tx-idles": "C9", "enter-loader-ignores-magic": "C11", "no-leading-delimiter": "C12",
                 "loader-keeps-app-valid": "L3", "loader-hash-unchecked": "L3", "loader-repeat-refused": "L2",
                 "loader-board-unchecked": "L3", "loader-gap-accepted": "L3",
                 "loader-answers-application-commands": "scenario a_loader_answers_only_the_update_messages",
                 "loader-restart-ignored": "L3", "loader-ready-hides-app": "L1", "loader-reply-limit-unstated": "L1",
                 "loader-reply-limit-over-cap": "L1"}
        for bug, check in cases.items():
            with self.subTest(bug):
                results = _sim(bug, checks=[check])
                self.assertEqual(results[check].status, "FAIL", str(results[check]))

    def test_a_loader_failure_leaves_the_checks_after_it_their_own_results(self):
        # Each bug leaves the simulator in its loader where it fails: without a valid application (the wrong board is
        # taken, which invalidates it) or with one (C11's wrong magic reboots into the loader). The runner brings the
        # application back, so the scenario after it and the checks after it pass.
        scenarios = ["a_wrong_board_is_refused", "a_bad_header_is_refused"]
        for bug, failing, checks in (("loader-board-unchecked", "scenario a_wrong_board_is_refused", ["C9", "L1"]),
                                     ("enter-loader-ignores-magic", "C11", ["C11", "L1"])):
            with self.subTest(bug):
                results = _sim(bug, checks=checks, scenarios=scenarios)
                self.assertEqual(results[failing].status, "FAIL", str(results[failing]))
                self.assertNotIn("afterwards", results[failing].detail)
                for name in [f"scenario {s}" for s in scenarios] + checks:
                    if name != failing:
                        self.assertEqual(results[name].status, "PASS", str(results[name]))

    def test_each_signal_reading_bug_fails_the_check_of_each_profile(self):
        for bug in ("rssi-cached", "rssi-no-reading", "rssi-not-held"):
            with self.subTest(bug):
                results = _sim(bug, checks=["Q10", "F10"])
                for check in ("Q10", "F10"):
                    self.assertEqual(results[check].status, "FAIL", str(results[check]))
                    self.assertIn("not a fresh reading", results[check].detail)

    def test_a_port_that_misses_the_carrier_or_answers_nonsense_fails_each_profile(self):
        for bug, text in (("rssi-blind", "below the lower edge"), ("rssi-loud", "above the upper edge")):
            with self.subTest(bug):
                results = _sim(bug, checks=["Q10", "F10"])
                for check in ("Q10", "F10"):
                    self.assertEqual(results[check].status, "FAIL", str(results[check]))
                    self.assertIn(text, results[check].detail)

    def test_a_port_that_ignores_force_fails_the_forced_case_of_each_profile(self):
        # The retune waits for the reception in progress, so the `get_rssi` behind it is answered `radio_busy`.
        results = _sim("force-ignored", checks=["Q10", "F10"])
        for check in ("Q10", "F10"):
            self.assertEqual(results[check].status, "FAIL", str(results[check]))
            self.assertIn("a forced rx_on during a reception: get_rssi", results[check].detail)
            self.assertIn("radio_busy", results[check].detail)

    def test_a_port_that_cuts_a_reception_without_reporting_it_fails_the_forced_case_at_once(self):
        # Silent: no rx_abort. Wrong frequency: the abort names the new frequency, so the cut reception has none. Wrong
        # reason: tx_started. Each is a fault of the port, never taken again as an attempt with nothing to abort.
        for bug, text in (("forced-retune-silent", "ended with no rx_abort(forced_retune)"),
                          ("forced-abort-wrong-freq", "ended with no rx_abort(forced_retune)"),
                          ("forced-abort-wrong-reason", "was reported as rx_abort(tx_started), not forced_retune")):
            with self.subTest(bug=bug):
                results = _sim(bug, checks=["Q10", "F10"])
                for check in ("Q10", "F10"):
                    self.assertEqual(results[check].status, "FAIL", str(results[check]))
                    self.assertIn("a forced rx_on during a reception: the reception", results[check].detail)
                    self.assertIn(text, results[check].detail)
                    self.assertNotIn("attempt 1:", results[check].detail)

    def test_the_forced_rx_on_follows_the_carrier_by_a_seeded_random_delay_of_up_to_one_strobe_period(self):
        draws, real = [], conformance.random.Random

        class Recording(real):
            def uniform(self, a, b):
                value = super().uniform(a, b)
                draws.append((self.seed_used, a, b, value))
                return value

            def __init__(self, seed):
                super().__init__(seed)
                self.seed_used = seed

        with unittest.mock.patch.object(conformance.random, "Random", Recording):
            results = _sim(checks=["Q10"])
        self.assertEqual(results["Q10"].status, "PASS", str(results["Q10"]))
        self.assertEqual({(seed, a, b) for seed, a, b, _ in draws},
                         {(conformance.RANDOM_PHASE_SEED, 0, conformance.RefRadioAirDriver.carrier_period_us())})
        self.assertTrue(all(0 <= value <= b for _, _, b, value in draws))

    def test_a_forced_retune_that_finds_no_reception_in_progress_is_taken_again_and_reported(self):
        results = _sim("forced-gap-once", checks=["Q10", "F10"])
        for check in ("Q10", "F10"):
            self.assertEqual(results[check].status, "PASS", str(results[check]))
            self.assertIn("case a forced rx_on during a reception: 2 attempts (attempt 1: no reception in progress to "
                          "abort)", results[check].detail)

    def test_a_forced_case_with_no_reception_in_progress_in_any_attempt_fails(self):
        with unittest.mock.patch.object(conformance, "forced_retune_fault",
                                        return_value=conformance.NOTHING_IN_PROGRESS):
            results = _sim(checks=["Q10", "F10"])
        for check in ("Q10", "F10"):
            self.assertEqual(results[check].status, "FAIL", str(results[check]))
            self.assertIn("none of 5 attempts found a reception in progress to abort", results[check].detail)
            self.assertIn("case a forced rx_on during a reception: 5 attempts", results[check].detail)

    def test_a_slow_reply_after_a_forced_retune_fails(self):
        real = conformance._get_rssi

        def late_after_force(bench, radio, prelude=None, seen=None):
            level, reply_us = real(bench, radio, prelude, seen)
            return level, reply_us + (1e6 if seen is not None else 0)  # `seen` is given only in the forced case

        stated = {name: 3000 for name in (conformance.IEEE_154, conformance.GFSK)}
        with unittest.mock.patch.object(conformance, "_get_rssi", late_after_force), \
                unittest.mock.patch.object(bridle, "rssi_reply_bound_us", lambda entry: stated[entry["id"]]):
            results = _sim(checks=["Q10", "F10"])
        for check in ("Q10", "F10"):
            self.assertEqual(results[check].status, "FAIL", str(results[check]))
            self.assertIn("get_rssi after a forced rx_on was answered after", results[check].detail)

    def test_readings_after_the_first_that_go_stale_fail_each_profile(self):
        # The first reading of each case is right; readings 2 to 5 return the quiet level from before the carrier,
        # on every attempt.
        results = _sim("rssi-stale-later", checks=["Q10", "F10"], attempts=3)
        for check in ("Q10", "F10"):
            self.assertEqual(results[check].status, "FAIL", str(results[check]))
            self.assertIn("readings 2, 3, 4, 5 of 5", results[check].detail)
            self.assertIn("below the lower edge", results[check].detail)
            self.assertIn("3 attempts (attempt 1: readings 2, 3, 4, 5 of 5", results[check].detail)

    def test_one_dip_among_the_later_readings_passes_on_the_first_attempt(self):
        results = _sim("rssi-dip-later", checks=["Q10", "F10"], attempts=3)
        for check in ("Q10", "F10"):
            self.assertEqual(results[check].status, "PASS", str(results[check]))
            self.assertRegex(results[check].detail, r"case right after a retune: 1 attempt;")
            self.assertNotIn("2 attempts", results[check].detail)

    def test_two_dips_among_the_later_readings_fail_every_attempt(self):
        results = _sim("rssi-dip-two-later", checks=["Q10", "F10"], attempts=3)
        for check in ("Q10", "F10"):
            self.assertEqual(results[check].status, "FAIL", str(results[check]))
            self.assertIn("readings 2, 4 of 5", results[check].detail)
            self.assertIn("3 attempts", results[check].detail)

    def test_a_first_reading_in_a_dip_fails_that_attempt_and_the_retry_passes(self):
        results = _sim("rssi-dip-first-once", checks=["Q10", "F10"], attempts=3)
        for check in ("Q10", "F10"):
            self.assertEqual(results[check].status, "PASS", str(results[check]))
            self.assertIn("case right after a retune: 2 attempts (attempt 1: reading 1, ", results[check].detail)
            self.assertIn("below the lower edge", results[check].detail)
            self.assertEqual(results[check].detail.count("attempts ("), 1)  # the other cases took one attempt
            self.assertIn("case right after a send: 1 attempt;", results[check].detail)

    def test_a_slow_reply_in_an_attempt_that_was_retried_still_fails(self):
        # The reading that fell in the dip (attempt 1 of the first case) is made late; the retry must not hide it.
        real = conformance._get_rssi

        def late_when_quiet(bench, radio, prelude=None, seen=None):
            level, reply_us = real(bench, radio, prelude, seen)
            # The forced case reads a frequency that is quiet by design (`seen` is given only there).
            return level, reply_us + (1e6 if level <= stub_coproc.QUIET_DBM and seen is None else 0)

        stated = {name: 3000 for name in (conformance.IEEE_154, conformance.GFSK)}
        with unittest.mock.patch.object(conformance, "_get_rssi", late_when_quiet), \
                unittest.mock.patch.object(bridle, "rssi_reply_bound_us", lambda entry: stated[entry["id"]]):
            results = _sim("rssi-dip-first-once", checks=["Q10", "F10"], attempts=3)
        for check in ("Q10", "F10"):
            self.assertEqual(results[check].status, "FAIL", str(results[check]))
            self.assertIn("right after a retune was answered after", results[check].detail)
            self.assertIn("case right after a retune: 2 attempts (attempt 1: reading 1, ", results[check].detail)

    def test_a_retry_that_fails_otherwise_still_reports_the_earlier_attempts(self):
        # Attempt 1 of the first case reads its first level in the dip; attempt 2 gets no reply.
        real, dipped = conformance._get_rssi, []

        def no_reply_after_the_dip(bench, radio, prelude=None, seen=None):
            retune_case = prelude is not None and seen is None  # not the forced case, which reads a quiet frequency
            if retune_case and dipped:  # the first reading of the retune case, on its retry
                raise conformance.CheckFailed("get_rssi got no reply")
            level, reply_us = real(bench, radio, prelude, seen)
            dipped.extend([True] if retune_case and level <= stub_coproc.QUIET_DBM else [])
            return level, reply_us

        with unittest.mock.patch.object(conformance, "_get_rssi", no_reply_after_the_dip):
            results = _sim("rssi-dip-first-once", checks=["Q10"], attempts=3)
        self.assertEqual(results["Q10"].status, "FAIL", str(results["Q10"]))
        self.assertIn("right after a retune: get_rssi got no reply; case right after a retune: 2 attempts (attempt 1: "
                      "reading 1, ", results["Q10"].detail)

    def test_only_the_lower_edge_is_retried(self):
        # A median above the upper edge is the port's answer, not a gap of the carrier: one attempt, then the verdict.
        results = _sim("rssi-loud", checks=["Q10", "F10"], attempts=3)
        for check in ("Q10", "F10"):
            self.assertEqual(results[check].status, "FAIL", str(results[check]))
            self.assertIn("above the upper edge", results[check].detail)
            self.assertIn("case right after a retune: 1 attempt;", results[check].detail)

    def test_a_port_that_reads_loud_on_a_quiet_channel_fails_each_profile(self):
        results = _sim("rssi-loud-quiet", checks=["Q10", "F10"])
        for check in ("Q10", "F10"):
            self.assertEqual(results[check].status, "FAIL", str(results[check]))
            self.assertIn("a quiet channel reads", results[check].detail)

    def test_one_foreign_loud_quiet_reading_does_not_fail_a_correct_port(self):
        results = _sim("rssi-foreign-quiet", checks=["Q10", "F10"])
        for check in ("Q10", "F10"):
            self.assertEqual(results[check].status, "PASS", str(results[check]))

    def test_foreign_signals_in_single_readings_do_not_fail_a_correct_port(self):
        # The first reading lifted above the upper edge, or the second: the median of the five is still in the window.
        for variant in ("rssi-foreign-first", "rssi-foreign-later"):
            with self.subTest(variant):
                results = _sim(variant, checks=["Q10", "F10"])
                for check in ("Q10", "F10"):
                    self.assertEqual(results[check].status, "PASS", str(results[check]))

    def test_the_result_records_the_quiet_air(self):
        for check in ("Q10", "F10"):
            self.assertIn("quiet air, 20 readings each", self.good[check].detail)
            self.assertIn("0 at or above", self.good[check].detail)

    def test_a_level_held_over_a_send_fails_the_reading_right_after_the_send(self):
        results = _sim("rssi-held-over-send", checks=["Q10", "F10"])
        for check in ("Q10", "F10"):
            self.assertEqual(results[check].status, "FAIL", str(results[check]))
            self.assertIn("get_rssi right after a send", results[check].detail)

    def test_a_pending_reply_bound_is_reported_and_not_judged(self):
        # Mocked, so the test holds after the bound is stated in the .ksy.
        with unittest.mock.patch.object(bridle, "rssi_reply_bound_us", return_value=None):
            slow = _sim("rssi-slow", checks=["Q10", "F10"])
        for check in ("Q10", "F10"):
            self.assertEqual(slow[check].status, "PASS", str(slow[check]))
            self.assertIn("the reply bound is still pending", slow[check].detail)

    def test_a_slow_reading_fails_once_the_bound_is_stated(self):
        stated = {name: 3000 for name in (conformance.IEEE_154, conformance.GFSK)}
        with unittest.mock.patch.object(bridle, "rssi_reply_bound_us", lambda entry: stated[entry["id"]]):
            good = _sim(checks=["Q10", "F10"])
            slow = _sim("rssi-slow", checks=["Q10", "F10"])
        for check in ("Q10", "F10"):
            self.assertEqual(good[check].status, "PASS", str(good[check]))
            self.assertIn("within the 3000 µs bound", good[check].detail)
            self.assertEqual(slow[check].status, "FAIL", str(slow[check]))
            self.assertIn("bound is 3000 µs", slow[check].detail)

    def test_a_reading_held_behind_a_waiting_retune_fails_its_scenarios(self):
        names = ["get_rssi_behind_a_waiting_retune_is_busy", "gfsk_get_rssi_behind_a_waiting_retune_is_busy"]
        for name in names:
            self.assertEqual(self.good[f"scenario {name}"].status, "PASS", str(self.good[f"scenario {name}"]))
        # Held instead of refused, or refused and then still `radio_busy` once the retune has applied (the host asks again).
        for bug in ("rssi-held-behind-retune", "rssi-stays-busy"):
            with self.subTest(bug):
                results = _sim(bug, scenarios=names, checks=[])
                for name in names:
                    self.assertEqual(results[f"scenario {name}"].status, "FAIL", str(results[f"scenario {name}"]))

    def test_a_reading_during_the_shortest_dwell_is_fresh_and_in_time(self):
        gfsk = "gfsk_get_rssi_during_the_shortest_scan_dwell"
        for name in (gfsk, "get_rssi_during_the_shortest_scan_dwell"):
            self.assertEqual(self.good[f"scenario {name}"].status, "PASS", str(self.good[f"scenario {name}"]))

    def test_the_shortest_dwell_scenarios_fail_on_each_bug_of_a_reading_during_a_scan(self):
        names = ["gfsk_get_rssi_during_the_shortest_scan_dwell", "get_rssi_during_the_shortest_scan_dwell"]
        for bug in ("scan-dwell-not-extended", "rssi-scan-early", "rssi-scan-silent"):
            with self.subTest(bug):
                results = _sim(bug, scenarios=names, checks=[])
                for name in names:
                    self.assertEqual(results[f"scenario {name}"].status, "FAIL", str(results[f"scenario {name}"]))

    def test_the_shortest_dwell_scenarios_hold_for_any_reading_time(self):
        names = ["gfsk_get_rssi_during_the_shortest_scan_dwell", "get_rssi_during_the_shortest_scan_dwell"]
        for variant in ("reading-immediate", "reading-213us"):  # an already listening receiver, a receiver that settles
            with self.subTest(variant):
                results = _sim(variant, scenarios=names, checks=[])
                for name in names:
                    self.assertEqual(results[f"scenario {name}"].status, "PASS", str(results[f"scenario {name}"]))

    def test_a_hop_to_the_frequency_the_radio_is_on_does_not_restart_it(self):
        names = ["scan_on_one_frequency_keeps_a_frame_in_progress", "gfsk_scan_on_one_frequency_keeps_a_frame_in_progress"]
        for name in names:
            self.assertEqual(self.good[f"scenario {name}"].status, "PASS", str(self.good[f"scenario {name}"]))
        results = _sim("scan-restarts-same-frequency", scenarios=names, checks=[])
        for name in names:
            self.assertEqual(results[f"scenario {name}"].status, "FAIL", str(results[f"scenario {name}"]))

    FORCED_SAME_FREQUENCY = ["forced_rx_on_to_the_current_frequency_keeps_the_frame",
                             "gfsk_forced_rx_on_to_the_current_frequency_keeps_the_preamble"]
    FORCED_CANCELS = ["forced_rx_on_to_the_current_frequency_cancels_a_waiting_retune",
                      "gfsk_forced_rx_on_to_the_current_frequency_cancels_a_waiting_retune"]
    FORCED_REPLACES = ["forced_rx_on_replaces_a_waiting_retune", "gfsk_forced_rx_on_replaces_a_waiting_retune"]

    def _forced_scenarios_fail_with(self, bug: str, names: list[str]) -> None:
        for name in names:
            self.assertEqual(self.good[f"scenario {name}"].status, "PASS", str(self.good[f"scenario {name}"]))
        results = _sim(bug, scenarios=names, checks=[])
        for name in names:
            self.assertEqual(results[f"scenario {name}"].status, "FAIL", str(results[f"scenario {name}"]))

    def test_a_forced_rx_on_to_the_current_frequency_that_restarts_the_receiver_fails_its_scenarios(self):
        self._forced_scenarios_fail_with("forced-same-frequency-restarts", self.FORCED_SAME_FREQUENCY + self.FORCED_CANCELS)

    def test_a_forced_rx_on_to_the_current_frequency_that_leaves_a_waiting_retune_fails_its_scenarios(self):
        self._forced_scenarios_fail_with("forced-cancel-ignored", self.FORCED_CANCELS)

    def test_a_forced_rx_on_that_leaves_a_waiting_retune_waiting_fails_its_scenarios(self):
        self._forced_scenarios_fail_with("forced-keeps-waiting-retune", self.FORCED_REPLACES)

    def test_a_scan_that_cuts_the_frame_it_should_wait_for_fails_its_scenarios(self):
        names = ["get_rssi_behind_a_waiting_scan_is_busy", "gfsk_get_rssi_behind_a_waiting_scan_is_busy"]
        for name in names:
            self.assertEqual(self.good[f"scenario {name}"].status, "PASS", str(self.good[f"scenario {name}"]))
        results = _sim("scan-cuts-frame", scenarios=names, checks=[])
        for name in names:
            self.assertEqual(results[f"scenario {name}"].status, "FAIL", str(results[f"scenario {name}"]))

    def test_a_waiting_retune_that_outlives_an_idle_fails_its_scenario(self):
        name = "a_later_command_replaces_one_that_waits"
        self.assertEqual(self.good[f"scenario {name}"].status, "PASS", str(self.good[f"scenario {name}"]))
        results = _sim("waiting-outlives-idle", scenarios=[name], checks=[])
        self.assertEqual(results[f"scenario {name}"].status, "FAIL", str(results[f"scenario {name}"]))

    def test_a_refused_command_that_drops_a_waiting_retune_fails_its_scenario(self):
        name = "a_refused_command_leaves_a_waiting_one_waiting"
        self.assertEqual(self.good[f"scenario {name}"].status, "PASS", str(self.good[f"scenario {name}"]))
        results = _sim("refused-drops-waiting", scenarios=[name], checks=[])
        self.assertEqual(results[f"scenario {name}"].status, "FAIL", str(results[f"scenario {name}"]))

    def test_a_refused_scan_that_idles_the_radio_fails_its_scenario(self):
        name = "scenario rx_scan_refused_keeps_receive_state"
        self.assertEqual(self.good[name].status, "PASS")
        results = _sim("refused-scan-idles", scenarios=["rx_scan_refused_keeps_receive_state"], checks=[])
        self.assertEqual(results[name].status, "FAIL", str(results[name]))

    def test_an_idle_behind_a_transmission_that_is_not_applied_fails_its_scenario(self):
        # After the `tx` with `then_rx` the radio receives on the frame's frequency unless the `idle` behind it was
        # applied, and the scenario puts a frame on that frequency.
        name = "scenario commands_during_a_transmission_are_acked_at_once_and_applied_after_it"
        self.assertEqual(self.good[name].status, "PASS", str(self.good[name]))
        results = _sim("tx-ignores-idle", scenarios=["commands_during_a_transmission_are_acked_at_once_and_applied_after_it"],
                       checks=[])
        self.assertEqual(results[name].status, "FAIL", str(results[name]))

    def test_a_frame_dropped_by_idle_is_neither_aborted_nor_delivered(self):
        name = "scenario idle_drops_a_frame_in_progress"
        self.assertEqual(self.good[name].status, "PASS")
        for bug in ("idle-aborts-frame", "idle-delivers-frame"):
            with self.subTest(bug):
                results = _sim(bug, scenarios=["idle_drops_a_frame_in_progress"], checks=[])
                self.assertEqual(results[name].status, "FAIL", str(results[name]))

    def test_each_short_frame_bug_fails_what_looks_for_it(self):
        scenarios = ["short_frames_below_rx_min_psdu_are_dropped", "short_frame_with_bad_fcs_is_dropped"]
        names = [f"scenario {n}" for n in scenarios]
        for name in names + ["Q9"]:
            self.assertEqual(self.good[name].status, "PASS", str(self.good[name]))
        cases = {"min-psdu-ignored": {"Q9", *names}, "min-psdu-inclusive": {"Q9", *names},
                 "short-not-counted": {"Q9", *names}, "short-no-hold": {names[0]}}
        for bug, failing in cases.items():
            with self.subTest(bug):
                results = _sim(bug, checks=["Q9"], scenarios=scenarios)
                self.assertEqual({n for n, r in results.items() if r.status == "FAIL"}, failing,
                                 {n: str(r) for n, r in results.items()})

    def test_a_gfsk_bug_leaves_the_other_gfsk_checks_alone(self):
        for bug, check in (("gfsk-cca-ignored", "F8"), ("gfsk-rx-len", "F4"), ("gfsk-sync-wrong", "F2")):
            with self.subTest(bug):
                results = _sim(bug, checks=["F2", "F3", "F4", "F5", "F7", "F8"], scenarios=[])
                self.assertEqual({n for n, r in results.items() if r.status == "FAIL"}, {check})

    def test_a_gfsk_failure_names_what_was_wrong(self):
        details = {bug: _sim(bug, checks=[check], scenarios=[])[check].detail
                   for bug, check in (("gfsk-sync-wrong", "F2"), ("gfsk-short-preamble", "F3"), ("gfsk-rx-len", "F4"),
                                      ("gfsk-no-timeout", "F5"), ("gfsk-scan-hops-in-preamble", "F7"),
                                      ("gfsk-cca-ignored", "F8"))}
        self.assertIn("sync word", details["gfsk-sync-wrong"])
        self.assertIn("preamble", details["gfsk-short-preamble"])
        self.assertIn("rx_capture_bytes", details["gfsk-rx-len"])
        self.assertIn("rx_start", details["gfsk-no-timeout"])
        self.assertIn("not received", details["gfsk-scan-hops-in-preamble"])
        self.assertIn("channel_busy", details["gfsk-cca-ignored"])

    def test_a_bug_leaves_the_other_checks_alone(self):
        results = _sim("cca-ignored", checks=["Q1", "Q2", "Q3", "Q4", "Q5", "Q7", "C7", "Q8"])
        self.assertEqual({n for n, r in results.items() if n.startswith(("C", "Q")) and r.status == "FAIL"}, {"Q8"})

    def test_a_scenario_fails_on_a_transmission_that_is_missing_or_wrong(self):
        results = _sim("tx-bad-fcs", scenarios=["tx_cca_busy_then_clear", "short_strobe_slot_times"], checks=[])
        for name in ("scenario tx_cca_busy_then_clear", "scenario short_strobe_slot_times"):
            self.assertEqual(results[name].status, "FAIL")
            self.assertIn("no transmission matches", results[name].detail)

    def test_a_scenario_fails_on_an_event_that_comes_late(self):
        results = _sim("late-rx", scenarios=["retune_deferred_during_frame"], checks=[])
        self.assertRegex(results["scenario retune_deferred_during_frame"].detail, "after its deadline")

    def test_q6_is_the_retune_scenarios(self):
        results = _sim("retune-cuts-frame", checks=["Q6"], scenarios=["retune_deferred_during_frame",
                                                                      "retune_forced_during_frame"])
        self.assertEqual(results["Q6"].status, "FAIL")
        self.assertIn("retune_deferred_during_frame", results["Q6"].detail)
        self.assertEqual(results["scenario retune_forced_during_frame"].status, "PASS")

    def test_q6_is_skipped_when_its_scenarios_are_not_selected(self):
        results = _sim(checks=["Q6"], scenarios=["liveness_stats_reply"])
        self.assertEqual(results["Q6"].status, "SKIP")

    def test_the_run_ends_with_the_link_bound_as_later_checks_expect(self):
        # C7 moves the host binding to the second link and back; Q8 after it must still work.
        results = _sim(checks=["C7", "Q8"], scenarios=[])
        self.assertEqual({r.status for r in results.values()}, {"PASS"})

    def test_c7_waits_for_the_boot_after_each_soft_reset_before_it_sends_anything(self):
        # SPECIFICATION.md §2.2: after a `soft_reset` a host sends nothing until the co-processor has booted.
        log = []
        real_send, real_wait = conformance.Peer.send, conformance.wait_boot_ready

        def send(peer, msg, fields=None, *args, **kwargs):
            log.append(("send", msg, id(peer)))
            return real_send(peer, msg, fields, *args, **kwargs)

        def wait(peer, *args, **kwargs):
            log.append(("boot", id(peer)))
            return real_wait(peer, *args, **kwargs)

        with unittest.mock.patch.object(conformance.Peer, "send", send), \
                unittest.mock.patch.object(conformance, "wait_boot_ready", wait):
            results = _sim(checks=["C7"], scenarios=[])
        self.assertEqual(results["C7"].status, "PASS", str(results["C7"]))
        resets = [i for i, entry in enumerate(log) if entry[:2] == ("send", "soft_reset")]
        self.assertGreaterEqual(len(resets), 2)
        for i in resets:
            self.assertEqual(log[i + 1][0], "boot", f"a command followed the `soft_reset` before the boot: {log[i:i + 2]}")

    def test_c7_fails_when_the_co_processor_does_not_boot_after_a_soft_reset(self):
        armed = []  # C7's own resets come after its first look at the binding; the boot of the check's start is real
        real_wait, real_link_in_use = conformance.wait_boot_ready, conformance._link_in_use

        def link_in_use(*args, **kwargs):
            armed.append(True)
            return real_link_in_use(*args, **kwargs)

        def wait(*args, **kwargs):
            return None if armed else real_wait(*args, **kwargs)

        with unittest.mock.patch.object(conformance, "wait_boot_ready", wait), \
                unittest.mock.patch.object(conformance, "_link_in_use", link_in_use):
            results = _sim(checks=["C7"], scenarios=[])
        self.assertEqual(results["C7"].status, "FAIL", str(results["C7"]))
        self.assertIn("did not boot after `soft_reset`", results["C7"].detail)

    def test_without_a_second_link_c7_is_skipped(self):
        session = air.SimSession(STUB)
        try:
            results = conformance.run(conformance.Peer(conformance.SimLink(session, 0)), ["C7"], [], 0.0,
                                      air.SimAirDriver(session))
        finally:
            session.close()
        self.assertEqual(results[0].status, "SKIP")
        self.assertIn("second link", results[0].detail)

    def test_a_release_build_may_send_no_info_or_debug_logs(self):
        session = air.SimSession(STUB)
        try:
            results = conformance.run(conformance.Peer(conformance.SimLink(session, 0)), ["C8"], [], 0.0,
                                      air.SimAirDriver(session), release_build=True)
        finally:
            session.close()
        self.assertEqual(results[0].status, "FAIL")  # the stub logs at `info` whatever the build
        self.assertIn("info", results[0].detail)

    def test_without_air_the_air_checks_are_skipped_with_the_reason(self):
        results = _run(checks=["Q1", "Q7"])
        self.assertEqual({(n, r.status) for n, r in results.items() if n in ("Q1", "Q7")},
                         {("Q1", "SKIP"), ("Q7", "SKIP")})
        self.assertIn("reference radio", results["Q1"].detail)


class AirHelpers(unittest.TestCase):
    def test_frame_times_follow_the_802154_layout(self):
        # scenarios.yaml: a 14-byte PSDU starting at 1500 µs has its SFD end at 1660 and ends at 2204.
        self.assertEqual(air.frame_times(1500, 14), (1500, 1660, 2204))
        self.assertEqual(air.frame_times(4200, 3), (4200, 4360, 4552))

    def test_the_fcs_helpers_agree_with_the_spec_example(self):
        psdu = bytes.fromhex(bridle.EXAMPLE_PSDU)
        self.assertEqual(air.with_fcs(psdu)[-2:].hex(), bridle.crc16_kermit(psdu).to_bytes(2, "little").hex())
        frame = air.AirFrame(2450000000, 0, 160, 704, 0x56, air.with_fcs(psdu))
        self.assertTrue(frame.fcs_ok)
        self.assertEqual((frame.phr, frame.payload), (len(psdu) + 2, psdu))
        self.assertFalse(air.AirFrame(0, 0, 0, 0, 0x56, air.with_fcs(psdu, bad=True)).fcs_ok)

    def test_a_device_time_maps_to_the_nearest_instant_on_the_wrapping_clock(self):
        driver = air.SimAirDriver(None)
        for now, device_t, want in ((100, 100, 100), (5_000_000, 5_000_000, 5_000_000),
                                    ((1 << 32) + 50, 40, (1 << 32) + 40), ((1 << 32) - 20, 30, (1 << 32) + 30)):
            driver.session = type("S", (), {"now_us": lambda self, now=now: now})()
            self.assertEqual(driver.to_air_us(device_t), want)


class GfskAirHelpers(unittest.TestCase):
    def test_gfsk_frame_times_follow_the_bit_rate(self):
        # scenarios.yaml: a 1024-byte preamble, a 3-byte sync word and 48 bytes at 38.4 kb/s.
        start, sync, end = air.gfsk_frame_times(0, 1024, 3, 48, 38400)
        self.assertEqual((start, round(sync), round(end)), (0, 213958, 223958))
        self.assertEqual(air.gfsk_frame_times(100, 480, 0, 0, 38400), (100, 100100.0, 100100.0))

    def test_an_air_log_reads_both_kinds_of_lines(self):
        session = air.SimSession.__new__(air.SimSession)
        session.request = lambda line: [
            "tx 2450000000 10 170 400 86 aabbcc",
            "txg 868950000 100 3000 3500 38400 8 57fd99 a0f0",
            "txg 868950000 4000 4500 4500 38400 100 - -"]
        self.assertEqual([f.freq_hz for f in session.air_log()], [2450000000])
        first, carrier = session.gfsk_air_log()
        self.assertEqual((first.preamble_bytes, first.sync, first.payload), (8, bytes.fromhex("57fd99"), b"\xa0\xf0"))
        self.assertEqual((carrier.sync, carrier.payload), (b"", b""))

    def test_the_sim_driver_sends_a_preamble_only_frame_without_sync_or_payload(self):
        sent = []
        driver = air.SimAirDriver(type("S", (), {"air": lambda self, frame: sent.append(frame),
                                                  "now_us": lambda self: 50})())
        times = driver.send_gfsk(868250000, preamble_bytes=480, sync=b"", payload=b"", bitrate_bps=38400)
        self.assertEqual(sent, [{"freq_hz": 868250000, "t_us": 50, "preamble_bytes": 480, "bitrate_bps": 38400,
                                 "level_dbm": air.DEFAULT_LEVEL_DBM}])
        self.assertEqual(times, (50, 100050.0, 100050.0))

    def test_a_reference_radio_with_an_802154_radio_cannot_send_or_hear_gfsk_raw(self):
        driver = conformance.RefRadioAirDriver.__new__(conformance.RefRadioAirDriver)
        with self.assertRaises(conformance.AirLimit):
            driver.send_gfsk(868950000, preamble_bytes=8, sync=b"", payload=b"", bitrate_bps=38400)
        with self.assertRaises(conformance.AirLimit):
            driver.gfsk_transmissions()

    def test_a_driver_without_gfsk_support_refuses(self):
        with self.assertRaises(NotImplementedError):
            air.AirDriver().send_gfsk(868250000, preamble_bytes=8, sync=b"", payload=b"", bitrate_bps=38400)
        with self.assertRaises(NotImplementedError):
            air.AirDriver().gfsk_transmissions()


class GfskScenarioPlayer(unittest.TestCase):
    """What the scenario player does with `gfsk_raw` air steps and transmissions."""
    SYNC = bytes.fromhex("57fd99")

    def _frame(self, preamble=1024, **changes) -> air.GfskAirFrame:
        sync_us = round(air.gfsk_frame_times(0, preamble, 3, 0, 38400)[1])
        fields = dict(freq_hz=868950000, start_us=0, sync_us=sync_us, end_us=sync_us + 833, bitrate_bps=38400,
                      preamble_bytes=preamble, sync=self.SYNC, payload=b"\xa0\xf0")
        return air.GfskAirFrame(**{**fields, **changes})

    def test_a_frame_is_measured_from_its_own_times(self):
        self.assertAlmostEqual(self._frame().measured_preamble_bytes, 1024, delta=0.01)
        self.assertAlmostEqual(self._frame(preamble=8).measured_preamble_bytes, 8, delta=0.01)

    def test_a_transmission_matches_its_expectation_within_one_preamble_byte(self):
        expect = {"freq_hz": 868950000, "preamble_bytes": 1024, "sync_hex": "57fd99", "payload_hex": "a0f0"}
        self.assertTrue(conformance._air_matches(self._frame(), expect))
        self.assertTrue(conformance._air_matches(self._frame(preamble=1025), expect))
        self.assertFalse(conformance._air_matches(self._frame(preamble=1026), expect))

    def test_a_transmission_with_another_frequency_sync_or_payload_does_not_match(self):
        expect = {"freq_hz": 868950000, "preamble_bytes": 1024, "sync_hex": "57fd99", "payload_hex": "a0f0"}
        for change in ({"freq_hz": 868250000}, {"sync": b"\x57\xfd\x98"}, {"payload": b"\xa0"}):
            self.assertFalse(conformance._air_matches(self._frame(**change), expect), change)

    def test_a_gfsk_frame_never_matches_an_802154_expectation_nor_the_other_way_round(self):
        self.assertFalse(conformance._air_matches(self._frame(), {"freq_hz": 868950000, "psdu_hex": "00"}))
        wifi = air.AirFrame(2450000000, 0, 160, 704, 0x56, air.with_fcs(b"\x01"))
        self.assertFalse(conformance._air_matches(wifi, {"freq_hz": 2450000000, "preamble_bytes": 8}))
        self.assertTrue(conformance._air_matches(wifi, {"freq_hz": 2450000000, "psdu_hex": "01"}))

    def test_the_match_takes_each_frame_once_and_names_a_missing_one(self):
        steps = [{"t_us": 2000, "expect_air": {"freq_hz": 868950000, "preamble_bytes": 1024, "sync_hex": "57fd99"}}]
        conformance._match_air(steps, [self._frame()], 0)
        with self.assertRaisesRegex(conformance.CheckFailed, "no transmission matches"):
            conformance._match_air(steps * 2, [self._frame()], 0)

    def _driver(self):
        sent = []
        session = type("S", (), {"air": lambda self, frame: sent.append(frame), "now_us": lambda self: 0})()
        return air.SimAirDriver(session), sent

    def test_an_air_step_is_sent_with_the_scenarios_bit_rate_and_checked_against_its_times(self):
        scenario = {"setup": [{"msg_type": "set_params", "fields": {"params": [{"id": "bitrate_bps", "value": 38400}]}}]}
        step = {"t_us": 1000, "air": {"freq_hz": 868950000, "preamble_bytes": 8, "sync_hex": "57fd99",
                                      "payload_hex": "a0f0", "sync_us": 3292, "end_us": 3708}}
        driver, sent = self._driver()
        conformance._put_on_air(driver, scenario, step, 0)
        self.assertEqual(sent[0]["bitrate_bps"], 38400)
        self.assertEqual(sent[0]["t_us"], 1000)
        step["air"]["end_us"] = 3800
        with self.assertRaisesRegex(conformance.CheckFailed, "not as gfsk_raw"):
            conformance._put_on_air(driver, scenario, step, 0)


LOADER_SCENARIOS = ["enter_loader_and_leave_it", "a_loader_answers_only_the_update_messages", "a_wrong_board_is_refused",
                    "an_update_replaces_the_application"]


class LoaderNotServed(unittest.TestCase):
    """A link the application's loader does not serve (`loader_link` 0): nothing that enters the loader is sent."""

    def test_the_loader_checks_and_scenarios_are_skipped_with_the_reason_and_the_rest_runs(self):
        for links in ("usb", "none"):  # the runner is on link 0, the UART-like one
            with self.subTest(links):
                results = _sim(checks=["C1", "C9", "C11", "L1", "L2", "L3", "L4"], scenarios=LOADER_SCENARIOS,
                               loader_links=links)
                for name in ("L1", *[f"scenario {s}" for s in LOADER_SCENARIOS]):
                    self.assertEqual(results[name].status, "SKIP", str(results[name]))
                    self.assertIn("the loader does not serve this link", results[name].detail)
                for name in ("L2", "L3", "L4"):  # their scenarios were skipped
                    self.assertEqual(results[name].status, "SKIP", str(results[name]))
                for name in ("C1", "C9", "C11"):
                    self.assertEqual(results[name].status, "PASS", str(results[name]))
                self.assertIn("on a link the loader does not serve", results["C11"].detail)

    def test_over_a_link_the_loader_serves_everything_runs(self):
        results = _sim(checks=["C11", "L1", "L2", "L3"], scenarios=LOADER_SCENARIOS, loader_links="uart")
        self.assertEqual({n for n, r in results.items() if r.status != "PASS"}, set(), str(results))
        self.assertNotIn("on a link the loader does not serve", results["C11"].detail)

    def test_an_application_that_enters_a_loader_that_does_not_serve_its_link_fails_c11(self):
        results = _sim("enter-loader-unserved-link", checks=["C11"], loader_links="usb")
        self.assertEqual(results["C11"].status, "FAIL", str(results["C11"]))
        self.assertIn("enter_loader on a link the loader does not serve", results["C11"].detail)

    def test_a_ready_with_the_cap_and_no_loader_link_counts_as_not_served(self):
        caps = {"loader_entry": True}
        self.assertFalse(conformance.Offer(caps=caps).loader_served)
        self.assertFalse(conformance.Offer(caps=caps, loader_link=0).loader_served)
        self.assertTrue(conformance.Offer(caps=caps, loader_link=1).loader_served)
        self.assertFalse(conformance.Offer(caps={}, loader_link=1).loader_served)

    def test_c11_sends_no_correct_enter_loader_when_the_ready_does_not_state_loader_link(self):
        sent = []
        application = conformance.Message("ready", 0, {"proto_major": bridle.PROTO_MAJOR}, 0.0)
        peer = unittest.mock.Mock()
        peer.send.side_effect = lambda msg, fields, seq=None: sent.append(msg)
        peer.request.return_value = (application, 0.0)
        with unittest.mock.patch.object(conformance, "_only_error", lambda _peer, send, *_args: send(1)), \
                unittest.mock.patch.object(conformance, "_offer",
                                           return_value=conformance.Offer(caps={"loader_entry": True})):
            with self.assertRaisesRegex(conformance.CheckFailed, "no loader_link"):
                conformance.check_c11(peer)
        self.assertNotIn("enter_loader", sent)
        self.assertIn("fw_begin", sent)  # the check ran up to the correct enter_loader

    def test_a_scenario_that_needs_the_loader_is_skipped_on_such_a_link_whatever_else_it_needs(self):
        scenario = {"profile": "any", "requires_device_caps": ["loader_entry"]}
        offer = conformance.Offer({0: {"gfsk_raw"}}, {"loader_entry": True}, loader_link=0)
        self.assertEqual(conformance._requirement_skip(scenario, offer), conformance.LOADER_NOT_SERVED)
        self.assertIsNone(conformance._requirement_skip(scenario, conformance.Offer(
            {0: {"gfsk_raw"}}, {"loader_entry": True}, loader_link=1)))

    def test_the_ready_check_wants_loader_link_exactly_with_the_cap(self):
        ready = next(v for v in conformance._vectors() if v["name"] == "ready_application_with_loader_entry")["fields"]
        self.assertEqual(conformance.missing_info(ready), [])
        stripped = {**ready, "info": [i for i in ready["info"] if i["id"] != "loader_link"]}
        self.assertEqual(conformance.missing_info(stripped), ["loader_link"])
        self.assertEqual(conformance.missing_info({**stripped, "caps": {"bootloader": True}}), [])
        with self.assertRaisesRegex(conformance.CheckFailed, "lacks required info"):
            conformance._ready_ok(conformance.Message("ready", 0, stripped, 0.0), "test")
        with self.assertRaisesRegex(conformance.CheckFailed, "without device cap loader_entry"):
            conformance._ready_ok(conformance.Message("ready", 0, {**ready, "caps": {"bootloader": True}}, 0.0), "test")
        bad = {**ready, "info": [{"id": "loader_link", "value": 2} if i["id"] == "loader_link" else i for i in ready["info"]]}
        with self.assertRaisesRegex(conformance.CheckFailed, "not 0 or 1"):
            conformance._ready_ok(conformance.Message("ready", 0, bad, 0.0), "test")

    def test_a_loader_does_not_send_loader_link(self):
        application = conformance.Message("ready", 0, next(
            v for v in conformance._vectors() if v["name"] == "ready_application_with_loader_entry")["fields"], 0.0)
        loader = next(v for v in conformance._vectors() if v["name"] == "ready_loader_with_app")["fields"]
        with_link = {**loader, "info": [*loader["info"], {"id": "loader_link", "value": 1}]}
        with self.assertRaisesRegex(conformance.CheckFailed, "no loader_link"):
            conformance._loader_ready_ok(conformance.Message("ready", 0, with_link, 0.0), "test", application)


class RequirementSkips(unittest.TestCase):
    """Why a scenario that needs two radios is not played."""
    SCENARIO = {"profile": "any", "requires_profiles": ["ieee802154_oqpsk_250k", "gfsk_raw"]}

    def test_it_runs_on_a_dual_band_device(self):
        offer = conformance.Offer({0: {"ieee802154_oqpsk_250k"}, 1: {"gfsk_raw"}})
        self.assertIsNone(conformance._requirement_skip(self.SCENARIO, offer))

    def test_it_is_skipped_on_one_radio_and_on_swapped_indices(self):
        one = conformance.Offer({0: {"ieee802154_oqpsk_250k"}})
        self.assertEqual(conformance._requirement_skip(self.SCENARIO, one), "radio 1 does not offer gfsk_raw")
        swapped = conformance.Offer({0: {"gfsk_raw"}, 1: {"ieee802154_oqpsk_250k"}})
        self.assertEqual(conformance._requirement_skip(self.SCENARIO, swapped),
                         "radio 0 does not offer ieee802154_oqpsk_250k")

    def test_it_is_skipped_when_the_radios_may_run_together(self):
        offer = conformance.Offer({0: {"ieee802154_oqpsk_250k"}, 1: {"gfsk_raw"}}, {"concurrent_radios": True})
        self.assertIn("concurrent_radios", conformance._requirement_skip(self.SCENARIO, offer))


class SerialReconnect(unittest.TestCase):
    """A serial link whose port drops off the bus and comes back (a USB co-processor that resets)."""

    def _link(self, *, opens_failing: int = 0, reads_fail: int = 0):
        import serial

        class Port:
            def __init__(self, fail_reads):
                self.fail_reads, self.written = fail_reads, b""

            def read(self, n):
                if self.fail_reads:
                    self.fail_reads -= 1
                    raise serial.SerialException("device reports readiness to read but returned no data")
                return b"hello"

            def write(self, data):
                self.written += data

            def close(self):
                pass

        opened = []

        def fake_serial(name, baud, timeout):
            if len(opened) >= 1 and opens_failing > len(opened) - 1:  # the first open works, reopening fails a while
                opened.append(None)
                raise serial.SerialException("no such port")
            port = Port(reads_fail if not opened else 0)
            opened.append(port)
            return port

        original = serial.Serial
        serial.Serial = fake_serial
        self.addCleanup(setattr, serial, "Serial", original)
        return conformance.SerialLink("/dev/x", 1_000_000, reconnect_s=5.0), opened

    def test_a_read_that_finds_the_port_gone_reopens_it_and_goes_on(self):
        link, opened = self._link(reads_fail=1)
        self.assertEqual(link.read(0.1), b"")  # the reconnect ate the time; the next read has data
        self.assertEqual(link.read(0.1), b"hello")
        self.assertEqual(len([p for p in opened if p is not None]), 3)  # the first open, and two for the reconnect

    def test_the_port_may_be_missing_for_a_while(self):
        link, opened = self._link(opens_failing=3, reads_fail=1)
        link.read(0.1)
        self.assertEqual(link.read(0.1), b"hello")
        self.assertEqual(opened.count(None), 3)

    def test_a_port_that_never_comes_back_is_an_error_after_the_deadline(self):
        import serial
        link, _ = self._link(opens_failing=10**6, reads_fail=1)
        link.reconnect_s = 0.3
        with self.assertRaises(serial.SerialException):
            link.read(0.1)


class BootReady(unittest.TestCase):
    """wait_boot_ready() reopens a serial port that stays silent after a reset."""

    class Deaf(conformance.Link):
        """A co-processor behind a port that is silent and deaf until it is reopened `needed` times: then it
        sends its boot `ready` once and answers every command with a `ready`."""

        settle_s = 0.0
        can_reopen = True

        def __init__(self, needed: int = 1, hears_from_start: bool = False):
            self.time, self.opens, self.needed, self.out = 0.0, 0, needed, []
            self.ready = stub_coproc.sim_ready("soft")
            self.hears_from_start = hears_from_start
            if hears_from_start:  # the boot ready is heard at once, though commands are not
                self._send(0, 0)

        def _send(self, seq, cmd_seq):
            self.out.append(bridle.frame(bridle.MSG_TYPE["ready"], seq, bridle.encode_body("ready", {**self.ready, "cmd_seq": cmd_seq}))[1])

        def now(self):
            return self.time

        def write(self, data):
            if self.opens >= self.needed:
                self._send(1, bridle.cobs_decode(data.strip(b"\x00"))[1])  # the command's seq

        def read(self, timeout_s):
            if self.out:
                return self.out.pop(0)
            self.time += timeout_s
            return b""

        def reopen(self):
            self.opens += 1
            if self.opens >= self.needed or self.hears_from_start:
                self._send(0, 0)  # a co-processor whose host has not spoken sends its boot ready again when the port opens

    def test_a_reset_scenario_that_loses_the_port_is_skipped_not_failed(self):
        scenario = {"setup": [], "steps": [{"t_us": 0, "reset": {}}, {"t_us": 2_000_000, "expect": {
            "msg_type": "ready", "seq": 0, "fields": {}}}]}
        link = self.Deaf()
        original = link.write

        def write(data):  # the soft_reset takes the port away
            link.port_losses += 1
            original(data)
        link.write = write
        was, conformance.BOOT_TIMEOUT_S = conformance.BOOT_TIMEOUT_S, 20.0  # as over USB: a port that went away needs seconds
        try:
            with self.assertRaises(conformance.Skip):
                conformance.play(conformance.Peer(link), scenario, 0.02)
        finally:
            conformance.BOOT_TIMEOUT_S = was
        self.assertEqual(link.opens, 1, "the deaf port was reopened until it answered, before the scenario returned")

    def test_c1_says_how_long_it_waited(self):
        was, conformance.BOOT_TIMEOUT_S = conformance.BOOT_TIMEOUT_S, 20.0
        try:
            with self.assertRaises(conformance.CheckFailed) as raised:
                conformance.check_c1(conformance.Peer(self.Deaf(needed=99)))
        finally:
            conformance.BOOT_TIMEOUT_S = was
        self.assertIn("within 20 s", str(raised.exception))

    def test_a_silent_port_is_reopened_and_the_ready_then_arrives(self):
        link = self.Deaf()
        got = conformance.wait_boot_ready(conformance.Peer(link), 20.0)
        self.assertIsNotNone(got)
        self.assertEqual(link.opens, 1)
        self.assertLessEqual(link.time, 4.5)  # reopened after about REOPEN_AFTER_S, not at the end of the timeout

    def test_a_port_that_hears_but_is_not_heard_is_reopened_until_a_hello_is_answered(self):
        link = self.Deaf(needed=3, hears_from_start=True)
        got = conformance.wait_boot_ready(conformance.Peer(link), 30.0)
        self.assertIsNotNone(got)
        self.assertEqual(got.seq, 0)  # the boot ready, not the hello's answer
        self.assertEqual(link.opens, 3)

    class StaleReady(conformance.Link):
        """A USB co-processor whose boot `ready` (cause `pin`) waited in the port's buffer while the first
        `lose` `soft_reset` commands were lost. It answers `hello` and, once a `soft_reset` arrives, sends
        a `ready` with `cause_after`."""

        settle_s = 0.0
        can_reopen = True

        def __init__(self, lose: int = 1, cause_after: str = "soft"):
            self.time, self.out, self.lose, self.cause_after, self.resets, self.seq = 0.0, [], lose, cause_after, 0, 0
            self._send("pin", 0)

        def _send(self, cause, cmd_seq):
            body = bridle.encode_body("ready", stub_coproc.sim_ready(cause, cmd_seq))
            self.out.append(bridle.frame(bridle.MSG_TYPE["ready"], self.seq, body)[1])
            self.seq = (self.seq + 1) % 256

        def now(self):
            return self.time

        def write(self, data):
            msg_type, seq = bridle.cobs_decode(data.strip(b"\x00"))[:2]
            if msg_type != bridle.MSG_TYPE["soft_reset"]:
                self._send("soft", seq)  # `hello`: answered, whatever the cause says
            elif self.resets >= self.lose:
                self._send(self.cause_after, 0)
            self.resets += msg_type == bridle.MSG_TYPE["soft_reset"]

        def read(self, timeout_s):
            if self.out:
                return self.out.pop(0)
            self.time += timeout_s
            return b""

        def reopen(self):
            pass

    def test_a_ready_that_is_not_the_resets_makes_the_reset_be_sent_again(self):
        link = self.StaleReady()
        link.write(bridle.frame(bridle.MSG_TYPE["soft_reset"], 1, b"")[1])  # the caller's soft_reset: lost
        got = conformance.wait_boot_ready(conformance.Peer(link), 20.0)
        self.assertEqual(conformance._reset_cause(got), "soft")
        self.assertEqual(link.resets, 2, "the caller's soft_reset and one more")

    def test_a_second_ready_that_is_not_soft_either_fails_naming_the_cause(self):
        link = self.StaleReady(cause_after="watchdog")
        link.write(bridle.frame(bridle.MSG_TYPE["soft_reset"], 1, b"")[1])
        with self.assertRaisesRegex(conformance.CheckFailed, "reset_cause watchdog, not soft"):
            conformance.wait_boot_ready(conformance.Peer(link), 20.0)
        self.assertEqual(link.resets, 2, "it is sent once more, not again and again")

    def test_a_reset_line_gives_cause_pin_and_a_caller_that_pulses_it_says_so(self):
        link = self.StaleReady()  # its ready says pin
        got = conformance.wait_boot_ready(conformance.Peer(link), 20.0, accepted_causes=("pin",))
        self.assertEqual(conformance._reset_cause(got), "pin")
        self.assertEqual(link.resets, 0, "nothing is sent again")

    def test_a_link_that_cannot_reopen_just_waits_out_the_timeout(self):
        class Quiet(conformance.Link):
            settle_s = 0.0
            time = 0.0

            def now(self):
                return self.time

            def write(self, data):
                pass

            def read(self, timeout_s):
                self.time += timeout_s
                return b""
        link = Quiet()
        self.assertIsNone(conformance.wait_boot_ready(conformance.Peer(link), 5.0))
        self.assertGreaterEqual(link.time, 5.0)


class ResetOnReenumeratingPort(unittest.TestCase):
    """A USB co-processor that reboots takes its port away for seconds, and a command sent before it has booted again
    is lost or reboots it once more (spec §2.2). The runner sends nothing between a reset and the boot `ready`, and
    leaves the co-processor booted and answering after every scenario that reset it."""

    class LosesPortAtReset(conformance.SimLink):
        """The simulated co-processor behind a port that goes away for `away_s` when a reset command is written.
        `commands` lists what was written. Like a serial port, the loss shows on the next read, which returns nothing;
        what the co-processor wrote meanwhile (the `ack` and the boot `ready`) is read after it."""

        can_reopen = True

        def __init__(self, sim, away_s: float = 5.5, loses_port: bool = True, deaf_after_reset: bool = False):
            """`deaf_after_reset`: after a reset nothing the host writes arrives any more (a co-processor that never
            comes back)."""
            super().__init__(sim, 0)
            self.away_s, self.loses_port, self.gone, self.commands = away_s, loses_port, False, []
            self.deaf_after_reset, self.deaf = deaf_after_reset, False

        def write(self, data: bytes) -> None:
            name = bridle.decode_message(bridle.cobs_decode(data.strip(b"\x00")))[0]
            self.commands.append(name)
            if self.deaf:
                return
            self.gone = self.gone or self.loses_port and name in conformance.RESET_COMMANDS
            self.deaf = self.deaf_after_reset and name in conformance.RESET_COMMANDS
            super().write(data)

        def read_timed(self, timeout_s: float):
            if self.gone:
                self.gone = False
                self.sim.advance(self.away_s * 1e6)
                self.port_losses += 1
                return []
            return super().read_timed(timeout_s)

        def reopen(self) -> None:
            pass

    SCENARIOS = {s["name"]: s for s in yaml.safe_load(conformance.data_path("scenarios.yaml").read_text())["scenarios"]}

    def setUp(self):
        self.session = air.SimSession(STUB)
        self.addCleanup(self.session.close)

    def _peer(self, **link_args):
        self.link = self.LosesPortAtReset(self.session, **link_args)
        peer = conformance.Peer(self.link)
        self.session.advance(1)
        peer.take()  # the boot `ready` of the simulator's own start
        return peer

    def test_no_command_reaches_the_co_processor_between_a_reset_and_its_ready(self):
        peer = self._peer()
        with self.assertRaisesRegex(conformance.Skip, "re-enumerated"):
            conformance.play(peer, self.SCENARIOS["boot_handshake"], 0.0)
        # The scenario's later `hello` (2.1 s) and `soft_reset` (4.2 s) are not sent when the port comes back; the only
        # command after the reset is the `hello` that proves the reopened port answers.
        self.assertEqual(self.link.commands, ["soft_reset", "hello"])

    def test_the_next_scenarios_setup_is_accepted_after_the_reset_scenario_was_skipped(self):
        peer = self._peer()
        with self.assertRaises(conformance.Skip):
            conformance.play(peer, self.SCENARIOS["boot_handshake"], 0.0)
        conformance._apply_setup(peer, self.SCENARIOS["tx_while_transmitting_is_busy"])  # raises when not accepted
        self.assertEqual(self.link.commands.count("soft_reset"), 1, "the co-processor was rebooted once, not twice")
        conformance.play(peer, self.SCENARIOS["liveness_stats_reply"], 0.02)  # its `get_stats` is answered, not met by a reboot

    def test_a_reset_scenario_that_fails_leaves_the_co_processor_answering(self):
        peer = self._peer(loses_port=False)
        scenario = {"setup": [], "steps": [
            {"t_us": 0, "reset": {}},
            {"t_us": 100_000, "expect": {"msg_type": "ready", "seq": 0, "fields": {"cmd_seq": 7}}}]}
        with self.assertRaises(conformance.CheckFailed):
            conformance.play(peer, scenario, 0.0)
        self.assertEqual(self.link.commands, ["soft_reset", "hello"])

    def test_a_step_due_together_with_the_reset_is_not_sent(self):
        peer = self._peer()
        scenario = {"setup": [], "steps": [
            {"t_us": 0, "reset": {}},
            {"t_us": 0, "host": {"msg_type": "get_stats", "seq": 1, "fields": {"reset_after_read": False}}},
            {"t_us": 100_000, "expect": {"msg_type": "ready", "seq": 0, "fields": {"cmd_seq": 0}}}]}
        with self.assertRaisesRegex(conformance.Skip, "re-enumerated"):
            conformance.play(peer, scenario, 0.0)
        self.assertEqual(self.link.commands, ["soft_reset", "hello"], "the get_stats due with the reset went out")

    def test_on_a_lost_port_the_probe_waits_for_the_boot_ready(self):
        peer = self._peer()
        with self.assertRaises(conformance.Skip):
            conformance.play(peer, self.SCENARIOS["boot_handshake"], 0.0)
        flow = [(r["dir"], r["msg_type"], r["fields"].get("cmd_seq")) for r in peer.recording]
        reset = flow.index(("host_to_coproc", "soft_reset", None))
        boot = flow.index(("coproc_to_host", "ready", 0), reset)
        self.assertLess(boot, flow.index(("host_to_coproc", "hello", None), reset), flow)

    def test_a_failed_recovery_keeps_the_scenarios_own_reason(self):
        peer = self._peer(loses_port=False, deaf_after_reset=True)
        scenario = {"setup": [], "steps": [
            {"t_us": 0, "reset": {}},
            {"t_us": 100_000, "expect": {"msg_type": "ready", "seq": 0, "fields": {"cmd_seq": 7}}}]}
        with self.assertRaises(conformance.CheckFailed) as failed:
            conformance.play(peer, scenario, 0.0)
        self.assertIn("does not answer `hello` after the scenario's reset", str(failed.exception))
        self.assertIn("the scenario had failed: ", str(failed.exception))
        self.assertIn("cmd_seq", str(failed.exception))

    def test_a_scenario_without_a_reset_sends_no_probe(self):
        peer = self._peer()
        conformance.play(peer, self.SCENARIOS["liveness_stats_reply"], 0.02)
        self.assertEqual(self.link.commands, ["get_stats"])

    def test_a_host_reset_command_counts_as_a_reset_step(self):
        self.assertTrue(conformance._resets({"t_us": 0, "host": {"msg_type": "soft_reset", "seq": 2, "fields": {}}}))
        self.assertTrue(conformance._resets({"t_us": 0, "host": {"msg_type": "enter_bootloader", "seq": 2, "fields": {}}}))
        self.assertTrue(conformance._resets({"t_us": 0, "reset": {}}))
        self.assertFalse(conformance._resets({"t_us": 0, "host": {"msg_type": "hello", "seq": 2, "fields": {}}}))


class ResetStandInSeq(unittest.TestCase):
    """The runner's stand-in for the reset line is a `soft_reset` whose `ack` is not an event; a scenario's own `ack`
    for a seq of its host steps is, whatever seq the peer's automatic counter is at."""

    class Scripted(conformance.Link):
        """A co-processor on a clock of its own (not lockstep) that acks every `soft_reset` and then sends its boot
        `ready`, and answers `hello` with a `ready`."""

        settle_s = 0.0

        def __init__(self):
            self.time, self.out = 0.0, []

        def _send(self, name, seq, fields):
            self.out.append(bridle.frame(bridle.MSG_TYPE[name], seq, bridle.encode_body(name, fields))[1])

        def now(self):
            return self.time

        def write(self, data):
            msg_type, seq = bridle.cobs_decode(data.strip(b"\x00"))[:2]
            if msg_type == bridle.MSG_TYPE["soft_reset"]:
                self._send("ack", 0, {"cmd_seq": seq})
                self._send("ready", 0, stub_coproc.sim_ready("soft"))
            else:
                self._send("ready", 1, stub_coproc.sim_ready("soft", seq))

        def read(self, timeout_s):
            if self.out:
                return self.out.pop(0)
            self.time += timeout_s
            return b""

    @staticmethod
    def _boot_ready(t_us):
        return {"t_us": t_us, "expect": {"msg_type": "ready", "seq": 0, "fields": {"cmd_seq": 0}}}

    def _play(self, scenario, next_seq):
        peer = conformance.Peer(self.Scripted())
        peer.next_seq = next_seq
        conformance.play(peer, scenario, 0.0)
        return peer

    def test_boot_handshake_keeps_its_own_ack_when_the_automatic_seq_is_its_soft_reset_seq(self):
        scenario = ResetOnReenumeratingPort.SCENARIOS["boot_handshake"]
        peer = self._play(scenario, 2)  # the stand-in's automatic seq is the scenario's `soft_reset` seq 2
        sent = [r["seq"] for r in peer.recording if r["dir"] == "host_to_coproc" and r["msg_type"] == "soft_reset"]
        self.assertEqual(len(sent), 2)
        self.assertNotEqual(sent[0], 2, "the stand-in takes a seq the scenario's host steps do not use")

    def test_every_reset_stand_in_has_its_own_seq_and_only_their_acks_are_ignored(self):
        scenario = {"setup": [], "steps": [
            {"t_us": 0, "reset": {}}, self._boot_ready(100_000),
            {"t_us": 1_000_000, "reset": {}}, self._boot_ready(1_100_000),
            {"t_us": 2_000_000, "host": {"msg_type": "soft_reset", "seq": 2, "fields": {}}},
            {"t_us": 2_100_000, "expect": {"msg_type": "ack", "fields": {"cmd_seq": 2}}},
            self._boot_ready(2_200_000)]}
        peer = self._play(scenario, 1)  # automatic seqs 1 and 2 would be the stand-ins'
        sent = [r["seq"] for r in peer.recording if r["dir"] == "host_to_coproc" and r["msg_type"] == "soft_reset"]
        self.assertEqual(sent[2], 2)
        self.assertEqual(len({*sent}), 3, f"the stand-ins and the scenario's command share a seq: {sent}")
        self.assertNotIn(0, sent)

    def test_take_seq_skips_the_avoided_seqs_across_the_wrap_and_never_gives_0(self):
        peer = conformance.Peer(self.Scripted())
        peer.next_seq = 254
        self.assertEqual([peer.take_seq({254, 255, 1}) for _ in range(2)], [2, 3])
        peer.next_seq = 255
        self.assertEqual(peer.take_seq(), 255)
        self.assertEqual(peer.next_seq, 1)
        with self.assertRaises(ValueError):
            peer.take_seq(range(1, 256))


class ResultOrder(unittest.TestCase):
    """`run()` returns the results in the order they ran: the scenarios, then the checks."""

    def test_scenario_lines_come_before_the_check_lines_that_sum_them_up(self):
        link = conformance.ProcessLink(STUB)
        try:
            results = conformance.run(conformance.Peer(link), ["Q6", "C6"], FAST_SCENARIOS)
        finally:
            link.close()
        names = [r.name for r in results]
        self.assertEqual(names[0], "scenario liveness_stats_reply")
        self.assertEqual([n for n in names if not n.startswith("scenario ")], ["C6", "Q6"])
        self.assertLess(max(i for i, n in enumerate(names) if n.startswith("scenario ")),
                        min(i for i, n in enumerate(names) if not n.startswith("scenario ")))

    def test_without_a_co_processor_the_skipped_scenarios_are_still_listed_first(self):
        names = [r.name for r in conformance.run(None)]
        first_check = next(i for i, n in enumerate(names) if not n.startswith("scenario "))
        self.assertTrue(all(n.startswith("scenario ") for n in names[:first_check]))
        self.assertFalse(any(n.startswith("scenario ") for n in names[first_check:]))
        self.assertGreater(first_check, 0)


class ClockAndLinks(unittest.TestCase):
    """The peer follows its link's clock, not the wall's."""

    class Scripted(conformance.Link):
        """A link whose clock only moves when it is read, and which delivers one frame per read."""

        def __init__(self, frames: list[bytes]):
            self.frames, self.time = frames, 0.0

        def write(self, data: bytes) -> None:
            self.written = data

        def now(self) -> float:
            return self.time

        def read_timed(self, timeout_s: float):
            self.time += 10.0  # far more than any wall-clock deadline would allow in a test
            return [(self.time, self.frames.pop(0))] if self.frames else []

    def _ready_wire(self) -> bytes:
        decoded, _ = bridle.frame(bridle.MSG_TYPE["rx_overflow"], 0, bridle.encode_body("rx_overflow", {"dropped": 3}))
        return bridle.cobs_encode(decoded) + b"\x00"

    def test_messages_are_stamped_and_deadlines_run_on_the_links_clock(self):
        peer = conformance.Peer(self.Scripted([self._ready_wire()]))
        message = peer.receive(60.0)  # a minute of the link's time
        self.assertEqual((message.name, message.at), ("rx_overflow", 10.0))
        self.assertIsNone(peer.receive(1.0))  # nothing left; one more read moves the clock past the deadline

    def test_the_recording_keeps_commands_and_events_for_the_session_linter(self):
        link = self.Scripted([self._ready_wire()])
        peer = conformance.Peer(link)
        peer.send("hello", {})
        peer.receive(1.0)
        self.assertEqual([(m["dir"], m["msg_type"]) for m in peer.recording],
                         [("host_to_coproc", "hello"), ("coproc_to_host", "rx_overflow")])

    def test_a_held_link_reads_nothing_until_released(self):
        class Wire(conformance.Link):
            reads = 0

            def read(self, timeout_s):
                Wire.reads += 1
                return b"\x01\x00"

        link = Wire()
        link.hold(True)
        self.assertEqual(link.read_timed(0.0), [])
        self.assertEqual(Wire.reads, 0)
        link.hold(False)
        self.assertEqual(len(link.read_timed(0.0)), 1)


class ExpectedResults(unittest.TestCase):
    RESULTS = [conformance.Result("C1", "PASS", "fine"),
               conformance.Result("F2", "SKIP", "no radio offers gfsk_raw"),
               conformance.Result("scenario x", "PASS", "1 event")]
    EXPECTED = "# comment\nC1 PASS\nF2 SKIP no radio offers\nscenario x PASS\n"

    def _diff(self, results, expected=EXPECTED):
        return conformance.expected_differences(results, expected)

    def test_identical_results_do_not_differ(self):
        self.assertEqual(self._diff(self.RESULTS), [])

    def test_a_pass_that_turns_into_a_skip_differs(self):
        changed = [conformance.Result("C1", "SKIP", "needs a reference radio"), *self.RESULTS[1:]]
        self.assertRegex(self._diff(changed)[0], "C1: expected PASS, got SKIP")

    def test_a_skip_for_another_reason_differs(self):
        changed = [self.RESULTS[0], conformance.Result("F2", "SKIP", "not implemented by this runner"),
                   self.RESULTS[2]]
        self.assertRegex(self._diff(changed)[0], "F2: SKIP for")

    def test_a_missing_and_an_unlisted_name_differ(self):
        self.assertRegex(self._diff(self.RESULTS[:2])[0], "scenario x: expected but not run")
        extra = [*self.RESULTS, conformance.Result("C99", "PASS", "new")]
        self.assertRegex(self._diff(extra)[0], "C99: PASS .* is not in the expected results")

    def test_a_fail_differs_from_a_pass(self):
        changed = [conformance.Result("C1", "FAIL", "broken"), *self.RESULTS[1:]]
        self.assertRegex(self._diff(changed)[0], "expected PASS, got FAIL")

    def test_the_command_line_exits_non_zero_on_a_difference(self):
        with tempfile.TemporaryDirectory() as tmp:
            expected = Path(tmp) / "expected.txt"
            expected.write_text("C6 PASS 52 vectors\n")  # a PASS the offline run does produce...
            argv = ["conformance.py", "--offline", "--expect", str(expected)]
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(conformance.main(argv), 1)  # ...but every other name is unlisted
                self.assertIn("is not in the expected results", err.getvalue())
                results = conformance.run(None)
                expected.write_text("".join(f"{r.name} {r.status}{' ' + r.detail if r.status == 'SKIP' else ''}\n"
                                            for r in results))
                self.assertEqual(conformance.main(argv), 0)


class RequiredInfo(unittest.TestCase):
    def test_missing_info_follows_the_ksy(self):
        ready = next(v for v in conformance._vectors() if v["name"] == "ready_dual_band")["fields"]
        self.assertEqual(conformance.missing_info(ready), [])
        stripped = {**ready, "info": [i for i in ready["info"] if i["id"] != "reset_cause"]}
        self.assertEqual(conformance.missing_info(stripped), ["reset_cause"])


class Matching(unittest.TestCase):
    """_match() against hand-made event lists: counts, order, deadlines, extra events."""

    START = 100.0

    def _msg(self, name: str, at_us: float, **fields) -> conformance.Message:
        return conformance.Message(name, 0, fields, self.START + at_us / 1e6)

    def _expect(self, name: str, t_us: int, count=None, **fields) -> dict:
        expect = {"msg_type": name, "fields": fields}
        if count:
            expect["count"] = {"min": count[0], "max": count[1]}
        return {"t_us": t_us, "expect": expect}

    def _match(self, expects, received):
        return conformance._match(expects, received, self.START, 0.0)

    def test_runs_and_order(self):
        received = [self._msg("rx_frame", 10, radio=0) for _ in range(3)] + [self._msg("tx_done", 20, cmd_seq=4)]
        self._match([self._expect("rx_frame", 50, (1, 8), radio=0), self._expect("tx_done", 50, cmd_seq=4)], received)
        with self.assertRaisesRegex(conformance.CheckFailed, "expected tx_done"):
            self._match([self._expect("tx_done", 50), self._expect("rx_frame", 50, (1, 8))], received)

    def test_deadline_and_extra_events(self):
        with self.assertRaisesRegex(conformance.CheckFailed, "after its deadline"):
            self._match([self._expect("stats", 50)], [self._msg("stats", 60)])
        with self.assertRaisesRegex(conformance.CheckFailed, "unexpected rx"):
            self._match([self._expect("stats", 50)], [self._msg("stats", 10), self._msg("rx_frame", 20)])


class SignalReadingRule(unittest.TestCase):
    """The one rule of Q10 and F10 (SPECIFICATION.md §11): the first reading and at least four of the five at or above the lower
    edge, the median of the readings at or below the upper edge."""

    LOWER, UPPER = -75, -53

    def fault(self, levels):
        return conformance.signal_reading_fault(levels, self.LOWER, self.UPPER)

    def test_readings_in_the_window_hold(self):
        self.assertIsNone(self.fault([-63, -63, -64, -63, -62]))

    def test_one_foreign_loud_reading_that_is_not_the_first_does_not_fail(self):
        self.assertIsNone(self.fault([-63, -49, -63, -63, -63]))

    def test_a_loud_first_reading_alone_does_not_fail(self):
        self.assertIsNone(self.fault([-49, -63, -63, -63, -63]))

    def test_two_loud_readings_of_five_do_not_fail(self):
        self.assertIsNone(self.fault([-49, -50, -63, -63, -63]))

    def test_three_loud_readings_of_five_fail_on_the_median(self):
        self.assertIn("median", self.fault([-49, -50, -48, -63, -63]))

    def test_a_first_reading_below_the_lower_edge_fails_however_the_others_read(self):
        self.assertIn("reading 1,", self.fault([-90, -63, -63, -63, -63]))
        self.assertIn("reading 1,", self.fault([-90, -63, -63, -90, -63]))

    def test_one_later_reading_below_the_lower_edge_holds(self):
        for place in range(1, 5):
            with self.subTest(place=place):
                levels = [-63] * 5
                levels[place] = -90
                self.assertIsNone(self.fault(levels))

    def test_two_later_readings_below_the_lower_edge_fail(self):
        self.assertIn("readings 3, 4 of 5", self.fault([-63, -63, -90, -90, -63]))
        self.assertIn("readings 2, 3, 4, 5 of 5", self.fault([-63, -90, -90, -90, -90]))

    def test_a_reading_at_the_lower_edge_is_not_below_it(self):
        self.assertIsNone(self.fault([-75, -90, -75, -75, -75]))

    def test_a_constant_loud_value_fails(self):
        self.assertIn("median", self.fault([-30] * 5))

    def test_an_even_number_of_readings_is_refused(self):
        with self.assertRaises(ValueError):
            self.fault([-63, -63])


class AttemptsClause(unittest.TestCase):
    """How a case of Q10 and F10 reports its attempts (SPECIFICATION.md §11)."""

    def test_one_attempt(self):
        self.assertEqual(conformance._attempts_clause("right after a retune", [], 3), "case right after a retune: 1 attempt")

    def test_a_retry_names_the_reason_of_each_earlier_attempt(self):
        self.assertEqual(conformance._attempts_clause("x", ["why 1"], 3), "case x: 2 attempts (attempt 1: why 1)")
        self.assertEqual(conformance._attempts_clause("x", ["why 1", "why 2"], 3),
                         "case x: 3 attempts (attempt 1: why 1; attempt 2: why 2)")

    def test_when_every_attempt_failed_the_last_reason_is_the_verdicts(self):
        self.assertEqual(conformance._attempts_clause("x", ["a", "b", "c"], 3), "case x: 3 attempts (attempt 1: a; attempt 2: b)")


class CarrierRetryReport(unittest.TestCase):
    """How a case of Q8 and F8 reports its attempts, with the same code as Q10 and F10 (SPECIFICATION.md §11)."""

    INTO = "the port transmitted into the carrier, which has no gaps"

    def test_a_clean_run_takes_one_attempt_per_case(self):
        results = _sim(checks=["Q8", "F8"], attempts=3)
        for check in ("Q8", "F8"):
            self.assertEqual(results[check].status, "PASS", str(results[check]))
            self.assertIn("case carrier on freq_hz: 1 attempt", results[check].detail)
            self.assertNotIn("attempts (", results[check].detail)
        self.assertIn("case carrier on freq_hz while rx_scan listens elsewhere: 1 attempt", results["Q8"].detail)

    def test_a_port_that_transmits_into_the_carrier_once_passes_on_the_retry_and_says_where(self):
        results = _sim("cca-miss-once", checks=["Q8", "F8"], attempts=3)
        for check in ("Q8", "F8"):
            self.assertEqual(results[check].status, "PASS", str(results[check]))
            self.assertIn(f"case carrier on freq_hz: 2 attempts (attempt 1: {self.INTO})", results[check].detail)
            self.assertEqual(results[check].detail.count("attempts ("), 1)
        self.assertIn("case carrier on freq_hz while rx_scan listens elsewhere: 1 attempt", results["Q8"].detail)

    def test_a_port_that_always_transmits_into_the_carrier_fails_with_every_attempt_listed(self):
        for bug, check in (("cca-ignored", "Q8"), ("gfsk-cca-ignored", "F8")):
            result = _sim(bug, checks=[check], attempts=3)[check]
            self.assertEqual(result.status, "FAIL", str(result))
            self.assertIn(f"expected error(channel_busy), got a tx_done: {self.INTO}", result.detail)
            self.assertIn(f"case carrier on freq_hz: 3 attempts (attempt 1: {self.INTO}; attempt 2: {self.INTO})",
                          result.detail)

    def test_a_conclusion_after_a_retry_that_fails_still_lists_the_earlier_attempt(self):
        # The level and "nothing on the air" are judged after the attempts: their failure carries the clause too.
        clause = f"case carrier on freq_hz: 2 attempts (attempt 1: {self.INTO})"
        with unittest.mock.patch.object(air.SimAirDriver, "power_overshoot_db", -30):  # every level is implausible
            results = _sim("cca-miss-once", checks=["Q8", "F8"], attempts=3)
        for check in ("Q8", "F8"):
            self.assertEqual(results[check].status, "FAIL", str(results[check]))
            self.assertIn("channel_busy reports", results[check].detail)
            self.assertIn(clause, results[check].detail)
        heard = [air.AirFrame(0, 0, 0, 0, 0, b"")]
        with unittest.mock.patch.object(air.SimAirDriver, "transmissions", lambda self, since_us=0.0: heard), \
                unittest.mock.patch.object(air.SimAirDriver, "gfsk_transmissions", lambda self, since_us=0.0: heard):
            results = _sim("cca-miss-once", checks=["Q8", "F8"], attempts=3)
        for check in ("Q8", "F8"):
            self.assertEqual(results[check].status, "FAIL", str(results[check]))
            self.assertIn(f"the co-processor transmitted on a busy channel; {clause}", results[check].detail)

    BLIND = "not observed and not judged: that the port sent nothing while the carrier was on"

    def test_q8_names_the_part_a_reference_radio_cannot_observe_and_only_then(self):
        # A reference radio cannot receive while it sends the carrier (ADR 0012): the pass says what it did not judge.
        self.assertNotIn(self.BLIND, _sim(checks=["Q8"], scenarios=[])["Q8"].detail)
        with unittest.mock.patch.object(air.SimAirDriver, "lockstep", False):
            result = _sim(checks=["Q8"], scenarios=[])["Q8"]
        self.assertEqual(result.status, "PASS", str(result))
        self.assertIn(self.BLIND, result.detail)

    def test_a_driver_with_one_attempt_gives_a_transmission_into_the_carrier_no_retry(self):
        result = _sim("cca-miss-once", checks=["Q8"], attempts=1)["Q8"]
        self.assertEqual(result.status, "FAIL", str(result))
        self.assertIn("case carrier on freq_hz: 1 attempt", result.detail)

    def test_the_report_is_one_helper_for_all_four_checks(self):
        # Breaking the helper's clause breaks Q8 and F8 as it breaks Q10 and F10: there is no second copy.
        with unittest.mock.patch.object(conformance, "_attempts_clause", lambda what, failed, allowed: "BROKEN"):
            results = _sim("cca-miss-once", checks=["Q8", "F8", "Q10", "F10"], attempts=3)
        for check in ("Q8", "F8", "Q10", "F10"):
            self.assertIn("BROKEN", results[check].detail, check)
            self.assertNotIn("1 attempt", results[check].detail, check)

    def test_the_simulator_places_a_transmission_before_in_or_after_the_carrier(self):
        driver = air.SimAirDriver(unittest.mock.Mock())
        driver.now_us = lambda: 5_000.0
        self.assertEqual(driver.carrier_position(5_000, 1_000.0, 9_000.0), "into the carrier, which has no gaps")
        self.assertEqual(driver.carrier_position(5_000, 6_000.0, 9_000.0), "before the carrier (1000 µs ahead of it)")
        self.assertEqual(driver.carrier_position(5_000, 1_000.0, 4_000.0), "after the carrier (1000 µs after its end)")

    def test_a_driver_whose_carrier_has_gaps_says_it_cannot_tell_where_the_check_fell(self):
        self.assertEqual(air.AirDriver().carrier_position(5_000, 0.0, 9_000.0), air.CARRIER_POSITION_UNKNOWN)
        self.assertIn("cannot tell", air.CARRIER_POSITION_UNKNOWN)


class AttemptsHelper(unittest.TestCase):
    """The loop and the clause of `_Attempts` (SPECIFICATION.md §11)."""

    def test_the_attempts_stop_at_the_first_that_passes(self):
        reasons = iter(["why 1", None])
        attempts = conformance._Attempts("x", 3)
        attempts.run(lambda: next(reasons))
        self.assertEqual(attempts.clause(), "case x: 2 attempts (attempt 1: why 1)")

    def test_every_attempt_is_taken_when_none_passes(self):
        attempts = conformance._Attempts("x", 3)
        attempts.run(lambda: "no")
        self.assertEqual(attempts.clause(), "case x: 3 attempts (attempt 1: no; attempt 2: no)")

    def test_a_check_that_fails_in_an_attempt_names_the_attempts_before_it(self):
        reasons = iter(["why 1"])

        def attempt():
            why = next(reasons, None)
            if why is None:
                raise conformance.CheckFailed("got no reply")
            return why

        with self.assertRaises(conformance.CheckFailed) as caught:
            conformance._Attempts("x", 3).run(attempt)
        self.assertEqual(str(caught.exception), "x: got no reply; case x: 2 attempts (attempt 1: why 1)")

    def test_a_failure_in_the_first_attempt_has_no_clause(self):
        def attempt():
            raise conformance.CheckFailed("got no reply")

        with self.assertRaises(conformance.CheckFailed) as caught:
            conformance._Attempts("x", 3).run(attempt)
        self.assertEqual(str(caught.exception), "x: got no reply")

    def test_a_conclusion_that_fails_carries_the_clause(self):
        attempts = conformance._Attempts("x", 3)
        attempts.run(lambda: None)
        with self.assertRaisesRegex(conformance.CheckFailed, "^too loud; case x: 1 attempt$"):
            attempts.require(False, "too loud")


class ForcedRetuneVerdict(unittest.TestCase):
    """forced_retune_fault(): what the events around a forced `rx_on` say about the reception it cut (SPECIFICATION.md §11)."""

    FREQ = 2_450_000_000

    @classmethod
    def _event(cls, name: str, radio: int = 0, freq_hz: int | None = None, **fields) -> conformance.Message:
        return conformance.Message(name, 0, {"radio": radio, "freq_hz": freq_hz or cls.FREQ, **fields}, 0.0)

    def _verdict(self, *events: conformance.Message) -> str | None:
        return conformance.forced_retune_fault(list(events), 0, self.FREQ)

    def test_a_reported_forced_retune_holds(self):
        self.assertIsNone(self._verdict(self._event("rx_start", stage="sync"),
                                        self._event("rx_abort", reason="forced_retune")))

    def test_a_reception_that_ended_or_never_began_was_not_in_progress(self):
        for events in ((), (self._event("rx_start", stage="sync"), self._event("rx_frame")),
                       (self._event("rx_start", stage="preamble"),
                        self._event("rx_abort", reason="no_sync_after_preamble")),
                       (self._event("rx_start", stage="sync", freq_hz=2_425_000_000),)):
            with self.subTest(events=[e.name for e in events]):
                self.assertEqual(self._verdict(*events), conformance.NOTHING_IN_PROGRESS)

    def test_a_reception_aborted_before_the_ack_of_the_rx_on_was_not_in_progress(self):
        # A strobe frame the radio lost (no_end_after_sync) just before the command: the forced rx_on found the gap
        # after it, which is no fault of the port.
        ack = conformance.Message("ack", 0, {"cmd_seq": 7}, 0.0)
        lost = (self._event("rx_start", stage="sync"), self._event("rx_abort", reason="no_end_after_sync"))
        self.assertEqual(conformance.forced_retune_fault([*lost, ack], 0, self.FREQ, 7), conformance.NOTHING_IN_PROGRESS)
        # After the ack the same abort is the reception the retune cut, reported with the wrong reason.
        fault = conformance.forced_retune_fault([lost[0], ack, lost[1]], 0, self.FREQ, 7)
        self.assertIn("rx_abort(no_end_after_sync), not forced_retune", fault)
        # Without the ack the runner cannot place the abort, and judges it as the reception the retune cut.
        self.assertIn("not forced_retune", conformance.forced_retune_fault(list(lost), 0, self.FREQ, 7))

    def test_a_reception_cut_without_its_abort_is_a_fault(self):
        for events, text in (
                ((self._event("rx_frame"), self._event("rx_start", stage="sync")), "rx_start(sync)"),
                ((self._event("rx_start", stage="preamble"),
                  self._event("rx_abort", reason="forced_retune", freq_hz=2_425_000_000)), "rx_start(preamble)"),
                ((self._event("rx_start", stage="sync"), self._event("rx_abort", reason="forced_retune", radio=1)),
                 "rx_start(sync)"),
                ((self._event("rx_start", stage="sync"), self._event("rx_abort", reason="tx_started")),
                 "rx_abort(tx_started)")):
            with self.subTest(text=text):
                fault = self._verdict(*events)
                self.assertNotIn(fault, (None, conformance.NOTHING_IN_PROGRESS))
                self.assertIn(text, fault)


class QuietReadingRule(unittest.TestCase):
    """The quiet-channel rule of Q10 and F10 (SPECIFICATION.md §11): the median of the quiet readings below the threshold."""

    THRESHOLD = -75

    def fault(self, levels):
        return conformance.quiet_reading_fault(levels, self.THRESHOLD)

    def test_a_quiet_series_holds(self):
        self.assertIsNone(self.fault([-95, -94, -95, -96, -95]))

    def test_two_loud_readings_of_five_do_not_fail(self):
        self.assertIsNone(self.fault([-30, -40, -95, -95, -95]))

    def test_three_loud_readings_of_five_fail_on_the_median(self):
        self.assertIn("a quiet channel reads", self.fault([-30, -40, -50, -95, -95]))

    def test_a_constant_loud_level_fails(self):
        self.assertIn("a quiet channel reads -30 dBm", self.fault([-30] * 5))

    def test_a_median_at_the_threshold_fails(self):
        self.assertIsNotNone(self.fault([-75, -75, -75, -95, -95]))

    def test_an_even_number_of_readings_is_refused(self):
        with self.assertRaises(ValueError):
            self.fault([-95, -95])

    def test_the_quiet_check_takes_as_many_readings_as_a_case_at_the_same_spacing(self):
        self.assertEqual(conformance.RSSI_READINGS, 5)
        asked = []
        real = conformance._get_rssi

        def spy(bench, radio, prelude=None, seen=None):
            asked.append(bench.air.now_us())
            return real(bench, radio, prelude, seen)

        with unittest.mock.patch.object(conformance, "_get_rssi", spy):
            _sim(checks=["Q10"], scenarios=[])
        first = asked[:conformance.RSSI_READINGS]
        self.assertEqual(len(first), conformance.RSSI_READINGS)
        self.assertEqual({round(b - a, -3) for a, b in zip(first, first[1:])}, {conformance.RSSI_SPACING_US})


if __name__ == "__main__":
    unittest.main()

