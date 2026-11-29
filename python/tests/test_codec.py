"""The reference codec decodes every vector back to its fields, and re-encodes them byte for byte."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from bridle import bridle


class DecodeEveryVector(unittest.TestCase):
    def test_round_trip(self):
        self.assertEqual(bridle.vector_errors(bridle.build_vectors()["vectors"]), [])

    def test_a_wrong_field_is_named(self):
        vectors = bridle.build_vectors()["vectors"]
        tampered = [dict(v, fields={**v["fields"], "radio": 7}) for v in vectors if v["name"] == "rx_on"]
        self.assertEqual(bridle.vector_errors(tampered), ["rx_on.radio: 0 != 7"])

    def test_clear_bits_compare_equal_to_absent_ones(self):
        self.assertEqual(bridle.field_mismatches({"caps": {"a": True, "b": False}}, {"caps": {"a": True}}), [])


class MaxPayloadBound(unittest.TestCase):
    """The radio descriptor's documented `max_payload_bytes` limit is exactly what fits: the largest `tx`
    (at_time, cca, a 32-byte strobe template) with that payload is one message, one byte more is not."""

    def test_documented_bound_is_exact(self):
        ksy = bridle.KSY_PATH.read_text()
        bound = int(re.search(r"id: max_payload_bytes\n\s+type: u1\n\s+doc: [^\n]*at most (\d+)", ksy).group(1))
        strobe = {"count": 1, "period_ns": 1, "main_gap_ns": 1, "counter_offset": 1, "counter_width": 2,
                  "counter_unit_ns": 1, "counter_adjust": 0, "frame_template": "00" * 32}

        def largest_tx(payload: int) -> bytes:
            fields = {"radio": 0, "freq_hz": 1, "then_rx": True, "t_main_start_us": 1, "cca_threshold_dbm": -70,
                      "strobe": strobe, "payload": "00" * payload}
            return bridle.frame(bridle.MSG_TYPE["tx"], 1, bridle.encode_body("tx", fields))[0]

        self.assertEqual(len(largest_tx(bound)), bridle.MAX_DECODED)
        with self.assertRaises(ValueError):
            largest_tx(bound + 1)


class DecodeRejects(unittest.TestCase):
    def test_malformed_bodies(self):
        for msg, body in (("rx_on", b"\x00\x01"), ("rssi", b"\x01\x00\x9c\x00"), ("enter_bootloader", b"\x00" * 4)):
            with self.subTest(msg), self.assertRaises(ValueError):
                bridle.decode_body(msg, body)

    def test_unknown_codes_stay_numbers(self):
        self.assertEqual(bridle.decode_body("error", bytes([5, 0x7E, 0, 0]))["code"], 0x7E)
        _, _, fields = bridle.decode_message(bridle.frame(0x7F, 1, b"\x01")[0])
        self.assertEqual(fields, {})


class VersionRule(unittest.TestCase):
    """The host's rule of SPECIFICATION.md §10.2, with the versions passed in."""

    def test_while_the_major_is_0_both_numbers_must_match(self):
        self.assertTrue(bridle.version_accepted((0, 6), (0, 6)))
        for theirs in ((0, 5), (0, 7), (1, 6)):
            self.assertFalse(bridle.version_accepted((0, 6), theirs), theirs)

    def test_from_1_0_any_minor_of_the_same_major_is_accepted(self):
        for theirs in ((1, 0), (1, 2), (1, 3), (1, 99)):
            self.assertTrue(bridle.version_accepted((1, 2), theirs), theirs)
        for theirs in ((2, 0), (0, 2), (0, 9)):
            self.assertFalse(bridle.version_accepted((1, 2), theirs), theirs)

    def test_this_package_accepts_its_own_version(self):
        self.assertTrue(bridle.version_accepted((bridle.PROTO_MAJOR, bridle.PROTO_MINOR),
                                                (bridle.PROTO_MAJOR, bridle.PROTO_MINOR)))

    def test_supports_asks_for_the_minor_that_defined_it(self):
        self.assertTrue(bridle.coproc_supports((1, 3), (1, 3)))
        self.assertTrue(bridle.coproc_supports((1, 4), (1, 3)))
        self.assertFalse(bridle.coproc_supports((1, 2), (1, 3)))
        self.assertFalse(bridle.coproc_supports((2, 9), (1, 3)))


class TxTimingLimits(unittest.TestCase):
    """The `at_time` limits of SPECIFICATION.md §5, "Parameter limits", that the simulators share."""

    RAMP_US = 40
    STROBE = {"count": 100, "period_ns": 1_000_000, "main_gap_ns": 1_000_000}  # first frame 100 ms before the main

    def untimely(self, main_after_arrival_us, strobe=None, timed=True):
        f = {"t_main_start_us": 0, **({"strobe": strobe} if strobe else {})} if timed else {}
        return bridle.untimely_tx(f, main_after_arrival_us, self.RAMP_US)

    def test_the_main_frame_starts_between_1_ms_and_1_1_s_after_the_command(self):
        self.assertEqual([self.untimely(us) for us in (999, 1_000, 1_100_000, 1_100_001)], [True, False, False, True])

    def test_the_first_strobe_frame_starts_at_least_the_ramp_up_after_the_command(self):
        self.assertTrue(self.untimely(100_039, self.STROBE))
        self.assertFalse(self.untimely(100_040, self.STROBE))

    def test_a_strobe_is_at_most_1_1_s_long(self):
        exactly = {"count": 1100, "period_ns": 1_000_000, "main_gap_ns": 100_000}  # its first frame 0.9 ms after arrival
        self.assertFalse(self.untimely(1_100_000, exactly))
        self.assertTrue(self.untimely(1_100_000, {**exactly, "period_ns": 1_000_001}))  # first frame still in time

    def test_a_tx_without_a_time_is_not_judged(self):
        self.assertFalse(self.untimely(0, self.STROBE, timed=False))


if __name__ == "__main__":
    unittest.main()
