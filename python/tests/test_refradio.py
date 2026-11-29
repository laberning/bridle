"""The reference-radio air driver (SPECIFICATION.md §11, §12): a second co-processor as the air of the
runner's air-side checks. A fake bench (bridle/testing/fake_world.py) stands in for the boards: the driver
and the unchanged checks run against it on a fake clock, in no real time."""

from __future__ import annotations

import unittest

from bridle import air
from bridle import bridle
from bridle import conformance

from bridle.testing import fake_world

CH20 = bridle.CH20
PSDU = bytes.fromhex(bridle.EXAMPLE_PSDU)


def _bench(dev_build: bool = True) -> tuple[fake_world.World, conformance.RefRadioAirDriver, conformance.Bench]:
    """A bench with its reference radio configured, and a check's view of it."""
    world = fake_world.World()
    world.ref.dev_build = dev_build
    ref = conformance.Peer(world.ref)
    driver = conformance.RefRadioAirDriver(ref, clock=world.clock, sleep=world.sleep)
    driver.configure()
    dut = conformance.Peer(conformance.PumpedLink(world.dut, driver))
    return world, driver, conformance.Bench(dut, driver)


class Configure(unittest.TestCase):
    def test_the_reference_radio_listens_on_channel_20_with_the_io_sfd(self):
        world, driver, _ = _bench()
        self.assertEqual((world.ref.sfd, world.ref.freq, world.ref.listening), (air.IO_SFD, CH20, True))
        self.assertEqual(world.ref.event_mask, {"rx_fcs_bad"})

    def test_the_clock_follows_the_reference_radio_to_within_the_link_latency(self):
        world, driver, _ = _bench()
        for seconds in (0.0, 0.5, 3.0):
            world.advance(seconds)
            self.assertAlmostEqual(driver.now_us(), world.now_us + world.ref.epoch_us, delta=1_500)

    def test_the_clock_stays_right_when_the_host_clock_runs_a_percent_fast(self):
        # WSL2's clock drifted by 1 to 1.5 % against the boards' crystals; the estimate is refreshed from the
        # reference radio's own uptime instead of being extrapolated from the host clock for long.
        world = fake_world.World()
        drifting = lambda: world.time_s * 1.012  # noqa: E731
        sleeping = lambda seconds: world.advance(seconds / 1.012)  # noqa: E731
        world.ref.now = drifting  # the link stamps arrivals with the same host clock the driver reads
        driver = conformance.RefRadioAirDriver(conformance.Peer(world.ref), clock=drifting, sleep=sleeping)
        driver.configure()
        worst = 0.0
        for _ in range(30):
            driver.sleep_us(300_000)
            worst = max(worst, abs(driver.now_us() - (world.now_us + world.ref.epoch_us)))
        self.assertLess(worst, 10_000, f"the estimate was {worst:.0f} µs off at worst")

    def test_a_reference_radio_without_strobe_is_refused(self):
        world = fake_world.World()
        ready = {**fake_world.stub_coproc.SIM_READY}
        radio = {**fake_world.stub_coproc.RADIO_154, "strobe_jitter_us": 0, "caps": {"cca": True}}
        ready["info"] = [{"id": "radio", "value": radio} if i["id"] == "radio" else i for i in ready["info"]]
        fake_world.stub_coproc.SIM_READY, saved = ready, fake_world.stub_coproc.SIM_READY
        try:
            with self.assertRaises(conformance.AirLimit):
                conformance.RefRadioAirDriver(conformance.Peer(world.ref), clock=world.clock,
                                              sleep=world.sleep).configure()
        finally:
            fake_world.stub_coproc.SIM_READY = saved


class Sync(unittest.TestCase):
    def test_the_two_clocks_are_tied_to_a_few_microseconds(self):
        world, driver, bench = _bench()
        peer = bench.peer
        peer.send("soft_reset", {})
        peer.wait_for(1, lambda m: m.name == "ready")
        peer.send("rx_on", {"radio": 0, "freq_hz": CH20, "force": False})
        world.dut.sfd = air.IO_SFD
        world.advance(0.001)
        driver.sync(peer, 0, CH20)
        for _ in range(3):
            world.advance(1.234)
            device_t = world.dut.clock_us()
            self.assertAlmostEqual(driver.to_air_us(device_t), world.now_us + world.ref.epoch_us, delta=2)
            self.assertEqual(driver.to_device_us(driver.to_air_us(device_t)), device_t)

    def test_mapping_before_a_sync_is_a_limit_not_a_guess(self):
        _, driver, _ = _bench()
        with self.assertRaises(conformance.AirLimit):
            driver.to_air_us(5)

    def test_a_co_processor_that_does_not_hear_the_reference_radio_fails(self):
        world, driver, bench = _bench()
        bench.peer.send("soft_reset", {})
        bench.peer.wait_for(1, lambda m: m.name == "ready")  # not listening: nothing to hear
        with self.assertRaises(conformance.CheckFailed):
            driver.sync(bench.peer, 0, CH20)


class Frames(unittest.TestCase):
    def _listening(self, world, bench, driver, event_mask=("rx_start",)):
        """The device under test, booted and set up through the check helper, tied to the clock."""
        return conformance._boot_154(bench, event_mask)

    def test_a_frame_goes_out_at_the_time_asked_and_reaches_a_listening_device(self):
        world, driver, bench = _bench()
        self._listening(world, bench, driver)
        at = driver.now_us() + 80_000
        times = driver.send(CH20, PSDU, at_us=at)
        self.assertEqual(times, air.frame_times(at, len(PSDU)))
        got = [m for m in bench.settle(200_000) if m.name == "rx_frame"]
        self.assertEqual(len(got), 1)
        # The device's SFD-end timestamp is the reference radio's start plus 160 µs, on the device clock.
        self.assertAlmostEqual(driver.to_air_us(got[0].fields["t_sync_us"]), at + air.SYNC_US, delta=2)

    def test_a_frame_with_another_sfd_goes_out_with_it_and_the_reference_radio_listens_with_the_io_sfd_again(self):
        world, driver, bench = _bench()
        self._listening(world, bench, driver)
        driver.send(CH20, PSDU, sfd=0xA7)
        got = [m for m in bench.settle() if m.name in ("rx_frame", "rx_start")]
        self.assertEqual(got, [])  # the device's SFD is 0x56
        self.assertEqual(world.ref.air_log[-1][2], PSDU)
        self.assertEqual(world.ref.sfd, air.IO_SFD)

    def test_a_frame_sooner_than_a_command_can_reach_the_reference_radio_is_a_limit(self):
        _, driver, _ = _bench()
        with self.assertRaises(conformance.AirLimit):
            driver.send(CH20, PSDU, at_us=driver.now_us() + 2_000)

    def test_two_frames_closer_than_one_command_can_follow_are_a_limit(self):
        _, driver, _ = _bench()
        at = driver.now_us() + 60_000
        driver.send(CH20, PSDU, at_us=at)
        with self.assertRaises(conformance.AirLimit):
            driver.send(CH20, PSDU, at_us=at + 2_000)
        driver.send(CH20, PSDU, at_us=at + 60_000)  # far enough

    def test_a_corrupted_fcs_needs_the_development_param(self):
        world, driver, bench = _bench()
        self._listening(world, bench, driver, ("rx_fcs_bad",))
        driver.send(CH20, PSDU, fcs_bad=True)
        got = [m for m in bench.settle() if m.name == "rx_frame"]
        self.assertEqual([m.fields["fcs"] for m in got], ["bad"])
        self.assertEqual(world.ref.fcs_xor, 0)  # consumed by the one frame

    def test_a_corrupted_fcs_covers_only_the_frames_asked_for_also_behind_another_frame(self):
        world, driver, bench = _bench()
        self._listening(world, bench, driver, ("rx_fcs_bad",))
        before = len(world.ref.air_log)
        now = driver.now_us()
        driver.send(CH20, PSDU, at_us=now + 10_000)  # sent to the radio: the next waits for its `tx_done`
        driver.send(CH20, PSDU, at_us=now + 20_000)  # waiting its turn when the corrupted one is asked for
        driver.send(CH20, PSDU, fcs_bad=True)
        for fcs_bad in (False, True):
            driver.sleep_us(100_000)
            driver.send(CH20, PSDU, fcs_bad=fcs_bad)
        driver.sleep_us(100_000)
        self.assertEqual([bad for _, _, _, bad in world.ref.air_log[before:]], [False, False, True, False, True])

    def test_a_release_build_reference_radio_cannot_corrupt_an_fcs_and_the_check_is_skipped(self):
        _, driver, _ = _bench(dev_build=False)
        with self.assertRaises(conformance.AirLimit) as caught:
            driver.send(CH20, PSDU, fcs_bad=True)
        self.assertIn("0x80", str(caught.exception))

    def test_the_power_is_the_level_asked_for_plus_the_path_loss(self):
        world, driver, _ = _bench()
        driver.path_loss_db = 30
        driver.send(CH20, PSDU, at_us=driver.now_us() + 60_000, level_dbm=-50)
        driver.sleep_us(70_000)
        self.assertEqual(world.ref.tx_power, -20)
        driver.send(CH20, PSDU, at_us=driver.now_us() + 60_000, level_dbm=-10)  # +20 would be above the radio's +8
        driver.sleep_us(70_000)
        self.assertEqual(world.ref.tx_power, 8)


class Trains(unittest.TestCase):
    def _train(self, count, spacing_us, gap_us):
        counters = list(range(count - 1, -1, -1))
        return [bytes([0, c >> 8, c & 0xFF]) for c in counters] + [PSDU]

    def test_a_train_closer_than_one_command_can_follow_is_one_strobe_with_the_right_counter(self):
        world, driver, bench = _bench()
        conformance._boot_154(bench)
        count, period, gap = 8, 1000.0, 1036.0  # vector tx_io2g4_short_wake_strobe
        start = driver.now_us() + 90_000
        times = driver.send_series(CH20, self._train(count, period, gap), spacing_us=period, at_us=start,
                                   main_gap_us=gap)
        self.assertEqual(len(times), count + 1)
        strobe = [f for name, f in world.ref.received if name == "tx"][-1]["strobe"]
        self.assertEqual((strobe["count"], strobe["period_ns"], strobe["main_gap_ns"], strobe["counter_adjust"],
                          strobe["counter_offset"], strobe["counter_width"]), (8, 1000000, 1036000, -1, 2, 1))
        # Counts below 256 vary only the low byte, so that is the window; the vector's two-byte window is the
        # same strobe with a wider counter.
        got = [m for m in bench.settle(300_000) if m.name == "rx_frame"]
        counters = [int.from_bytes(bytes.fromhex(m.fields["payload"])[1:3], "big") for m in got[:-1]]
        self.assertEqual(counters, list(range(count - 1, -1, -1)))
        self.assertEqual(got[-1].fields["payload"], conformance._payload(PSDU))

    def test_a_flood_of_a_hundred_frames_a_millisecond_apart_is_one_strobe(self):
        world, driver, bench = _bench()
        conformance._boot_154(bench)
        frames = [bytes([0x01, 0x69, 0x6F, 99 - i]) for i in range(100)]
        driver.send_series(CH20, frames, spacing_us=1000, at_us=driver.now_us() + 90_000)
        got = [m for m in bench.settle(400_000) if m.name == "rx_frame"]
        self.assertEqual(len(got), 100)
        self.assertEqual([bytes.fromhex(m.fields["payload"])[3] for m in got], list(range(99, -1, -1)))

    def test_a_train_that_is_not_a_falling_counter_is_a_limit(self):
        _, driver, _ = _bench()
        frames = [bytes([0x01, 0x69, 0x6F, i]) for i in range(10)]  # rising: a strobe counts down
        with self.assertRaises(conformance.AirLimit):
            driver.send_series(CH20, frames, spacing_us=1000, at_us=driver.now_us() + 90_000)

    def test_a_strobe_whose_counter_would_depend_on_rounding_is_a_limit(self):
        _, driver, _ = _bench()
        frames = self._train(8, 976.563, 976.563)  # a spacing that is no whole µs, the main gap a whole number of counter units
        with self.assertRaises(conformance.AirLimit):
            driver.send_series(CH20, frames, spacing_us=976.563, at_us=driver.now_us() + 90_000)

    def test_frames_closer_than_the_reference_radio_keeps_are_a_limit(self):
        # A frame of 3 bytes is 352 µs on the air; at 400 µs the gap is 48 µs, under the 71 µs the radio states.
        _, driver, _ = _bench()
        self.assertEqual(driver.strobe_min_gap_us, fake_world.stub_coproc.RADIO_154["strobe_min_gap_us"])
        with self.assertRaisesRegex(conformance.AirLimit, "strobe_min_gap_us"):
            driver.send_series(CH20, self._train(8, 400, 400), spacing_us=400, at_us=driver.now_us() + 90_000, main_gap_us=400)

    def test_frames_far_enough_apart_are_sent_one_by_one(self):
        world, driver, bench = _bench()
        conformance._boot_154(bench)
        frames = [bytes([0x01, 0x69, 0x6F, i]) for i in range(4)]  # any payloads: no strobe is needed
        before = [name for name, _ in world.ref.received].count("tx")
        driver.send_series(CH20, frames, spacing_us=20_000, at_us=driver.now_us() + 60_000)
        got = [m for m in bench.settle(200_000) if m.name == "rx_frame"]
        self.assertEqual(len(got), 4)
        self.assertEqual([name for name, _ in world.ref.received].count("tx") - before, 4)  # four commands, one each


class Carrier(unittest.TestCase):
    def test_the_carrier_is_on_the_air_when_it_returns_and_lasts(self):
        world, driver, bench = _bench()
        conformance._boot_154(bench)
        before = len(world.ref.air_log)
        driver.carrier(CH20, -50, 20_000)
        self.assertGreaterEqual(len(world.ref.air_log), before + 1)
        started = world.ref.air_log[before][1]
        self.assertLessEqual(started, world.now_us)
        frames = world.ref.air_log[before:]
        self.assertGreaterEqual(frames[-1][1] + 1_340 - frames[0][1], 20_000)  # about duration_us of frames
        self.assertTrue(all(len(f[2]) == 32 for f in frames))


    def test_the_carrier_leaves_the_gap_the_reference_radio_keeps(self):
        world, driver, bench = _bench()
        conformance._boot_154(bench)
        before = len(world.ref.air_log)
        driver.carrier(CH20, -50, 20_000)
        frames = world.ref.air_log[before:]
        airtime_us = air.frame_times(0, 32)[2]
        gaps = [b[1] - a[1] - airtime_us for a, b in zip(frames, frames[1:])]
        self.assertGreater(len(gaps), 2)
        self.assertGreaterEqual(min(gaps), driver.strobe_min_gap_us)


class CarrierPosition(unittest.TestCase):
    """The reference radio's carrier has gaps, and the runner cannot tell whether a port's clear-channel check fell in
    one (SPECIFICATION.md §11, ADR 0009): the clause says so and claims no more."""

    def test_a_transmission_during_the_reference_carrier_is_not_placed_in_a_gap_or_a_frame(self):
        _, driver, bench = _bench()
        conformance._boot_154(bench)
        start = driver.now_us()
        end = driver.carrier(CH20, -50, 20_000)
        inside = driver.to_device_us((start + end) / 2)
        self.assertEqual(driver.carrier_position(inside, start, end), air.CARRIER_POSITION_UNKNOWN)


class StepsBeforeTheTx(unittest.TestCase):
    """The steps before a `tx` (power) take as long as the link: the lead of a frame asked for "as soon as
    possible" starts after them, not before (SPECIFICATION.md §5, the radio refuses a first frame already due)."""

    SLOW_REPLY_S = 0.038  # a set_params over the USB link, as measured on a bench

    def _slow_params_bench(self):
        world, driver, bench = _bench()
        conformance._boot_154(bench)
        real = world.ref._set_params
        world.ref._set_params = lambda seq, f: world.schedule(world.now_us + self.SLOW_REPLY_S * 1e6, lambda: real(seq, f))
        driver._power_want = None  # the next frame needs a power step
        return world, driver

    def test_a_carrier_is_sent_in_time_when_the_power_step_is_slow(self):
        world, driver = self._slow_params_bench()
        before = len(world.ref.air_log)
        driver.carrier(CH20, -40, 100_000)  # a refusal of the radio (out_of_range, t_main_start_us) would raise AirLimit
        driver.sleep_us(150_000)
        self.assertGreater(len(world.ref.air_log), before)

    def test_a_frame_asked_for_as_soon_as_possible_is_not_late_when_the_power_step_is_slow(self):
        world, driver = self._slow_params_bench()
        before = len(world.ref.air_log)
        times = driver.send(CH20, PSDU, level_dbm=-40)  # a refusal of the radio (out_of_range, t_main_start_us) would raise AirLimit
        driver.sleep_us(100_000)
        self.assertEqual(len(world.ref.air_log), before + 1)
        # On the reference radio's own clock the frame starts when send() said it would.
        self.assertEqual(world.ref.air_log[before][1] + world.ref.epoch_us, round(times[0]))

    def test_a_frame_with_a_corrupted_fcs_is_not_late_when_its_steps_are_slow(self):
        world, driver = self._slow_params_bench()  # the power, the probe for param 0x80 and the param itself
        before = len(world.ref.air_log)
        driver.send(CH20, PSDU, level_dbm=-40, fcs_bad=True)  # a refusal of the radio would raise AirLimit
        driver.sleep_us(100_000)
        self.assertEqual([bad for _, _, _, bad in world.ref.air_log[before:]], [True])

    def test_a_train_placed_by_a_check_after_a_carrier_at_another_level_is_not_late_when_the_power_step_is_slow(self):
        world, driver = self._slow_params_bench()
        end = driver.carrier(CH20, -60, 50_000)  # as Q8 leaves the power: not the frames' default level
        driver.sleep_us(end - driver.now_us() + 20_000)
        count, period, gap = 8, 1000.0, 1036.0
        train = [bytes([0, 0, count - 1 - k]) for k in range(count)] + [PSDU]
        before = len(world.ref.air_log)
        start = driver.soonest_us() + 100  # as Q9 places its train; a refusal of the radio would raise AirLimit
        times = driver.send_series(CH20, train, spacing_us=period, at_us=start, main_gap_us=gap)
        driver.sleep_us(100_000)
        self.assertEqual(len(world.ref.air_log), before + count + 1)
        self.assertEqual(world.ref.air_log[before][1] + world.ref.epoch_us, round(times[0][0]))

    def test_a_frame_asked_for_as_soon_as_possible_goes_after_the_shot_in_flight_not_before_it(self):
        world, driver, bench = _bench()
        conformance._boot_154(bench)
        before = len(world.ref.air_log)
        _, _, first_end = driver.send(CH20, PSDU, at_us=driver.now_us() + 100_000)
        second = driver.send(CH20, PSDU)  # refused as two frames too close, or sent before the first's `tx_done`, if placed at now + lead
        self.assertGreaterEqual(second[0], first_end + driver.min_lead_us)
        driver.sleep_us(300_000)
        self.assertEqual(len(world.ref.air_log), before + 2)
        self.assertEqual(world.ref.air_log[before + 1][1] + world.ref.epoch_us, round(second[0]))

    def test_a_frame_behind_the_shot_in_flight_leaves_room_for_the_slow_steps_its_dispatch_takes(self):
        cases = {"another level": ({}, {"level_dbm": -40}), "a corrupted FCS": ({}, {"fcs_bad": True}),
                 "another SFD": ({}, {"sfd": 0xA7}), "after another SFD": ({"sfd": 0xA7}, {})}
        for what, (first, second) in cases.items():
            with self.subTest(what):
                world, driver = self._slow_params_bench()
                before = len(world.ref.air_log)
                driver.send(CH20, PSDU, at_us=driver.now_us() + 100_000, **first)
                times = driver.send(CH20, PSDU, **second)  # the radio would refuse it (out_of_range, t_main_start_us)
                driver.sleep_us(500_000)
                self.assertEqual(len(world.ref.air_log), before + 2)
                self.assertEqual(world.ref.air_log[before + 1][1] + world.ref.epoch_us, round(times[0]))


class LongTrains(unittest.TestCase):
    """A train's first frame, not its main frame, decides when the `tx` is sent: the radio refuses a train that could
    not begin on time (SPECIFICATION.md §5)."""

    def test_the_carrier_of_five_signal_readings_is_sent_in_time_for_its_first_frame(self):
        world, driver, bench = _bench()
        conformance._boot_154(bench)
        duration = conformance._rssi_carrier_us(driver) + driver.latency_slack_us  # what Q10 asks for
        self.assertGreater(duration, driver.DISPATCH_AHEAD_US)
        before = len(world.ref.air_log)
        driver.carrier(CH20, -50, duration)  # a refusal of the radio (out_of_range, t_main_start_us) would raise AirLimit
        driver.sleep_us(duration)
        self.assertGreaterEqual(world.ref.air_log[-1][1] - world.ref.air_log[before][1], duration)

    def test_a_long_train_far_ahead_is_sent_no_earlier_than_the_radio_takes_its_main_frame(self):
        world, driver, bench = _bench()
        conformance._boot_154(bench)
        count, period = 600, 1340.0  # 804 ms of strobe: sent DISPATCH_AHEAD_US before its first frame, too early
        frames = [bytes([0, c >> 8, c & 0xFF]) for c in range(count - 1, -1, -1)] + [PSDU]
        start = driver.now_us() + 1_500_000
        sent = [name for name, _ in world.ref.received].count("tx")
        driver.send_series(CH20, frames, spacing_us=period, at_us=start)  # a refusal would raise AirLimit
        driver.sleep_us(start + count * period + 20_000 - driver.now_us())
        self.assertEqual([name for name, _ in world.ref.received].count("tx"), sent + 1)
        self.assertEqual(world.ref.air_log[-1][2], PSDU)

    def test_a_train_that_cannot_be_sent_in_time_is_a_limit_before_the_radio_sees_it(self):
        world, driver, bench = _bench()
        conformance._boot_154(bench)
        sent = [name for name, _ in world.ref.received].count("tx")
        with self.assertRaisesRegex(conformance.AirLimit, "cannot be sent in time"):
            driver.carrier(CH20, -50, 990_000)  # the train alone fills the `at_time` limit, the lead time cannot fit
        with self.assertRaisesRegex(conformance.AirLimit, "count · period"):
            driver.carrier(CH20, -50, 1_300_000)  # more than 1.1 s of frames
        frames = [bytes([0, 0, c]) for c in range(19, -1, -1)] + [PSDU]  # main frame 22 ms ahead, first 2 ms
        with self.assertRaisesRegex(conformance.AirLimit, "sooner than the reference radio's command"):
            driver.send_series(CH20, frames, spacing_us=1000, at_us=driver.now_us() + 2_000)
        self.assertEqual([name for name, _ in world.ref.received].count("tx"), sent)

    def test_the_reference_radio_refuses_a_train_whose_first_frame_is_before_the_command(self):
        world, driver, bench = _bench()
        conformance._boot_154(bench)
        main = int(driver.now_us() + 90_000)
        strobe = {"count": 433, "period_ns": 1_340_000, "main_gap_ns": 1_340_000, "counter_unit_ns": 1_340_000,
                  "frame_template": "a5" * 32, "counter_offset": 0, "counter_width": 1, "counter_adjust": 0}
        seq = driver._command("tx", {"radio": 0, "freq_hz": CH20, "then_rx": True, "t_main_start_us": main % air.U32,
                                     "payload": "a5" * 32, "strobe": strobe})
        driver.sleep_us(20_000)
        refusal = driver._refused[seq].fields
        self.assertEqual((refusal["code"], refusal["detail"]), ("out_of_range", bridle.field_index("tx", "t_main_start_us")))


class CarrierPower(unittest.TestCase):
    def test_a_carrier_is_never_weaker_than_asked_though_the_steps_round_down(self):
        world, driver, bench = _bench()
        conformance._boot_154(bench)
        driver.path_loss_db = 35
        driver.carrier(CH20, -63, 20_000)  # -28 dBm at the reference radio: between the steps -20 and -40
        self.assertEqual(world.ref.tx_power, -20)
        self.assertEqual(driver.power_overshoot_db, 8)  # -20 against the -28 asked: Q8 allows for it

    def test_a_frame_is_never_weaker_than_asked_either(self):
        world, driver, _ = _bench()
        driver.path_loss_db = 35
        driver.send(CH20, PSDU, at_us=driver.now_us() + 60_000, level_dbm=-63)
        driver.sleep_us(70_000)
        self.assertEqual(world.ref.tx_power, -20)  # -28 dBm asked of the radio, between the steps -40 and -20


class DefaultLevel(unittest.TestCase):
    def test_frames_are_as_strong_as_the_reference_radio_can_make_them(self):
        world, driver, _ = _bench()
        driver.path_loss_db = 35
        self.assertEqual(driver.default_level_dbm, 8 - 35)  # its highest power less the path loss
        driver.send(CH20, PSDU, at_us=driver.now_us() + 60_000)  # no level named
        driver.sleep_us(70_000)
        self.assertEqual(world.ref.tx_power, 8)

    def test_a_level_can_be_named_for_the_bench_or_for_one_frame(self):
        world, driver, _ = _bench()
        driver.path_loss_db = 35
        driver._frame_level_dbm = -55
        self.assertEqual(driver.default_level_dbm, -55)
        driver.send(CH20, PSDU, at_us=driver.now_us() + 60_000, level_dbm=-63)  # one frame asks for another
        driver.sleep_us(70_000)
        self.assertEqual(world.ref.tx_power, -20)  # -28 dBm at the radio, up to its next step


class Refusals(unittest.TestCase):
    def test_a_refusal_from_the_reference_radio_is_a_limit_that_names_the_param(self):
        world, driver, _ = _bench()
        world.ref.dev_build = False  # a release build refuses the vendor param 0x80
        with self.assertRaises(conformance.AirLimit) as raised:
            driver._set_param({"id": 0x80, "raw": "0000"})
        self.assertIn("param 128", str(raised.exception))
        self.assertIn("unsupported", str(raised.exception))


class Reception(unittest.TestCase):
    def test_what_the_device_sends_is_reported_in_the_reference_clock(self):
        world, driver, bench = _bench()
        radio = conformance._boot_154(bench)
        since = driver.now_us()
        done, _ = conformance._transmit(bench, radio, payload=PSDU.hex())
        frames = driver.transmissions(since)
        self.assertEqual(len(frames), 1)
        frame = frames[0]
        self.assertEqual((frame.freq_hz, frame.sfd, frame.payload, frame.fcs_ok), (CH20, air.IO_SFD, PSDU, True))
        self.assertAlmostEqual(frame.start_us, driver.to_air_us(done.fields["t_main_start_us"]), delta=2)
        # a `since` just after the frame still lists it (the clock estimate is only good to a few ms), one well after does not
        self.assertEqual(len(driver.transmissions(frame.start_us + 1)), 1)
        self.assertEqual(driver.transmissions(frame.start_us + 2 * driver.CLOCK_TOLERANCE_US), [])


class ChecksAgainstTheReferenceRadio(unittest.TestCase):
    """The checks of the runner, unchanged, with a second co-processor as the air."""

    def test_q3_passes(self):
        _, _, bench = _bench()
        conformance.check_q3(bench)

    def test_q2_passes_with_a_development_build_reference_radio(self):
        _, _, bench = _bench()
        conformance.check_q2(bench)

    def test_q2_is_skipped_with_a_release_build_reference_radio(self):
        _, _, bench = _bench(dev_build=False)
        with self.assertRaises(conformance.Skip):
            conformance.check_q2(bench)

    def test_q1_passes(self):
        _, _, bench = _bench()
        conformance.check_q1(bench)

    def test_q5_passes_with_the_reply_placed_before_the_transmission(self):
        _, _, bench = _bench()
        conformance.check_q5(bench)


class ScanOverASlowLink(unittest.TestCase):
    """Q7 waits for the main frame's `rx_frame` with the link's latency allowed for, as every other check does."""

    def _q7(self, delay_us: float) -> str:
        world, driver, bench = _bench()
        world.dut.link_delay_us = delay_us
        return conformance.check_q7(bench)

    def test_q7_passes_on_a_prompt_link(self):
        self._q7(0)

    # The allowance every check gives a report on its way: SETTLE_US, the command lead and the links' latency.
    ALLOWANCE_US = (conformance.SETTLE_US + conformance.RefRadioAirDriver.min_lead_us
                    + conformance.RefRadioAirDriver.latency_slack_us)

    def test_q7_passes_when_the_rx_arrives_later_than_the_settle_time_but_within_the_allowance(self):
        self._q7(self.ALLOWANCE_US - 2_000)  # each of the three parts is needed to wait this long

    def test_q7_fails_when_the_rx_arrives_beyond_the_allowance(self):
        with self.assertRaisesRegex(conformance.CheckFailed, "main frame was not received"):
            self._q7(self.ALLOWANCE_US + 2_000)


class StaleReplies(unittest.TestCase):
    """A reply nobody collected must not answer a later command that reuses its cmd_seq (the link's seq wraps)."""

    @staticmethod
    def _next_seq(driver: conformance.RefRadioAirDriver) -> int:
        return driver.ref.next_seq

    def test_a_reply_left_under_a_reused_seq_does_not_answer_a_later_set_power(self):
        _, driver, _ = _bench()
        driver._replies[self._next_seq(driver)] = conformance.Message(
            "tx_done", self._next_seq(driver), {"cmd_seq": self._next_seq(driver), "t_main_end_us": 0}, 0.0)
        self.assertIsInstance(driver._set_power(0), int)  # the params_ack arrives, no "answered with tx_done"

    def test_a_refusal_left_under_a_reused_seq_does_not_refuse_a_later_command(self):
        _, driver, _ = _bench()
        seq = self._next_seq(driver)
        driver._refused[seq] = conformance.Message("error", seq, {"cmd_seq": seq, "code": "radio_busy", "detail": 0}, 0.0)
        self.assertIsInstance(driver._set_power(0), int)

    def test_transmit_now_returns_its_own_tx_done_not_a_stale_one(self):
        _, driver, _ = _bench()
        driver._ensure_power(-50)  # the power is set, so the tx below takes the next seq
        seq = self._next_seq(driver)
        stale = conformance.Message("tx_done", seq, {"cmd_seq": seq, "t_main_end_us": 0}, 0.0)
        driver._replies[seq] = stale
        done = driver._transmit_now(CH20, PSDU, level_dbm=-50)
        self.assertIsNot(done, stale)
        self.assertGreater(done.fields["t_main_end_us"], 0)


class Link(unittest.TestCase):
    def test_the_reference_radio_is_read_while_the_device_is_waited_for(self):
        class Quiet(conformance.Link):
            def read(self, timeout_s):
                return b""

        class Driver:
            """A driver on a clock that only moves when it sleeps or the link is read."""

            pumps, now = 0, 0.0

            def clock(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds

            def pump(self):
                self.pumps += 1

        class Idle(Quiet):
            def read(self, timeout_s):
                driver.now += timeout_s
                return b""

        driver = Driver()
        conformance.PumpedLink(Idle(), driver).read_timed(0.02)
        self.assertGreater(driver.pumps, 10)  # about once a millisecond
        held = Driver()
        link = conformance.PumpedLink(Quiet(), held)
        link.hold(True)
        link.read_timed(0.02)
        self.assertGreater(held.pumps, 10)  # the reference radio is read while the co-processor's link is held

    def test_a_wrapped_link_reports_the_ports_it_lost(self):
        class Inner(conformance.Link):
            port_losses = 3
        self.assertEqual(conformance.PumpedLink(Inner(), None).port_losses, 3)  # a reset scenario is skipped, not failed


class GfskChecks(unittest.TestCase):
    """The reference radio is 802.15.4 only: a `gfsk_raw` check that needs it to send or to receive `gfsk_raw` skips
    for that reason, before anything goes to either radio."""

    def test_a_check_that_needs_gfsk_raw_from_or_to_the_reference_radio_skips_with_the_reason(self):
        _, _, bench = _bench()
        for check, what in ((conformance.check_f2, "receives"), (conformance.check_f4, "sends")):
            with self.subTest(check.__name__), \
                    self.assertRaisesRegex(conformance.AirLimit, f"no reference radio that {what} gfsk_raw"):
                check(bench)


if __name__ == "__main__":
    unittest.main()
