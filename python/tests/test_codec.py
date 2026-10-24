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
    """The radio descriptor's documented `max_payload` limit is exactly what fits: the largest `tx`
    (at_time, cca, a 32-byte strobe template) with that payload is one message, one byte more is not."""

    def test_documented_bound_is_exact(self):
        ksy = bridle.KSY_PATH.read_text()
        bound = int(re.search(r"id: max_payload\n\s+type: u1\n\s+doc: [^\n]*at most (\d+)", ksy).group(1))
        strobe = {"count": 1, "period_ns": 1, "main_gap_ns": 1, "counter_offset": 1, "counter_width": 2,
                  "counter_unit_ns": 1, "counter_adjust": 0, "template": "00" * 32}

        def largest_tx(payload: int) -> bytes:
            fields = {"radio": 0, "freq_hz": 1, "then_rx": True, "t_main_us": 1, "cca_threshold_dbm": -70,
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


if __name__ == "__main__":
    unittest.main()
