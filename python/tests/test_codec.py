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


class LinkFraming(unittest.TestCase):
    """A frame on the link is `0x00 · COBS(message) · 0x00` (SPECIFICATION.md §2.2); an empty frame is no frame."""

    def setUp(self):
        self.decoded, self.wire = bridle.frame(bridle.MSG_TYPE["hello"], 7, b"")

    def _messages(self, chunks):
        return [bridle.deframe(chunk)[:2] for _, chunk in chunks]

    def test_a_sender_puts_a_delimiter_in_front_of_the_frame(self):
        self.assertEqual(bridle.link_bytes(self.wire), b"\x00" + self.wire)
        self.assertEqual(self.wire[-1:], b"\x00", "frame() keeps its trailing delimiter, so no vector changes")

    def test_a_noise_byte_before_a_frame_is_one_dropped_frame_and_the_frame_decodes(self):
        chunks = bridle.StreamDeframer().feed(b"\x02" + bridle.link_bytes(self.wire))
        self.assertEqual(len(chunks), 2)
        with self.assertRaises(ValueError):
            bridle.deframe(chunks[0][1])
        self.assertEqual(bridle.deframe(chunks[1][1])[:2], (bridle.MSG_TYPE["hello"], 7))

    def test_a_noise_byte_before_a_frame_without_the_delimiter_loses_the_frame(self):
        chunks = bridle.StreamDeframer().feed(b"\x02" + self.wire)
        self.assertEqual(len(chunks), 1)
        with self.assertRaises(ValueError):
            bridle.deframe(chunks[0][1])

    def test_an_empty_frame_is_no_frame(self):
        chunks = bridle.StreamDeframer().feed(b"\x00\x00\x00" + bridle.link_bytes(self.wire) + b"\x00")
        self.assertEqual(self._messages(chunks), [(bridle.MSG_TYPE["hello"], 7)])

    def test_the_delimiters_in_front_of_a_frame_are_counted_for_the_conformance_check(self):
        deframer = bridle.StreamDeframer()
        first = deframer.feed(bridle.link_bytes(self.wire))
        second = deframer.feed(bridle.link_bytes(self.wire))
        bare = deframer.feed(self.wire)
        self.assertEqual([chunks[0][0] for chunks in (first, second, bare)], [1, 2, 1])

    def test_a_frame_and_its_delimiters_may_arrive_in_pieces(self):
        stream = bridle.link_bytes(self.wire) * 2
        deframer = bridle.StreamDeframer()
        got = [frame for byte in stream for frame in deframer.feed(bytes([byte]))]
        self.assertEqual(self._messages(got), [(bridle.MSG_TYPE["hello"], 7)] * 2)
        self.assertEqual([zeros for zeros, _ in got], [1, 2])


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


class FirmwareImage(unittest.TestCase):
    """The image file of SPECIFICATION.md section 3.3: a header a host reads without the co-processor, then the body."""
    BODY = bytes(range(256)) * 3

    def test_a_built_image_reads_back(self):
        image = bridle.build_image(self.BODY, "board-a", "1.2.3", (0, 11))
        header, body = bridle.read_image(image)
        self.assertEqual(body, self.BODY)
        self.assertEqual((header["board"], header["fw_version"], header["body_bytes"]), ("board-a", "1.2.3", len(self.BODY)))
        self.assertEqual(len(image), bridle.IMAGE_HEADER_BYTES + len(self.BODY))

    def test_the_header_is_what_fw_begin_carries(self):
        header, _ = bridle.read_image(bridle.build_image(self.BODY, "board-a", "1"))
        self.assertEqual(bridle.decode_body("fw_begin", bridle.encode_body("fw_begin", header)), header)

    def test_names_as_long_as_the_info_tlvs_allow_fit_the_header(self):
        longest = "b" * bridle.IMAGE_STRING_BYTES  # info `board` and `fw_version` allow 32 bytes (SPECIFICATION.md §4)
        header, _ = bridle.read_image(bridle.build_image(self.BODY, longest, longest))
        self.assertEqual((header["board"], header["fw_version"]), (longest, longest))
        self.assertEqual(bridle.decode_body("fw_begin", bridle.encode_body("fw_begin", header)), header)
        with self.assertRaises(ValueError):
            bridle.build_image(self.BODY, longest + "b", "1")

    def test_a_damaged_file_is_refused(self):
        image = bytearray(bridle.build_image(self.BODY, "board-a", "1"))
        for what, broken in (("magic", bytes([image[0] ^ 1]) + bytes(image[1:])),
                             ("hash", bytes(image[:-1]) + bytes([image[-1] ^ 1])),
                             ("length", bytes(image[:-1]))):
            with self.subTest(what), self.assertRaises(ValueError):
                bridle.read_image(broken)

    def test_chunks_cover_the_body_in_order_and_never_exceed_the_bound(self):
        chunks = bridle.fw_data_chunks(self.BODY)
        self.assertEqual(b"".join(bytes.fromhex(c["data"]) for c in chunks), self.BODY)
        self.assertEqual([c["offset"] for c in chunks], list(range(0, len(self.BODY), bridle.FW_DATA_MAX_BYTES)))
        self.assertTrue(all(len(c["data"]) // 2 <= bridle.FW_DATA_MAX_BYTES for c in chunks))
        for bad in (0, bridle.FW_DATA_MAX_BYTES + 1):
            with self.assertRaises(ValueError):
                bridle.fw_data_chunks(self.BODY, bad)

    def test_the_largest_chunk_fits_one_message(self):
        data = {"offset": 0, "data": "00" * bridle.FW_DATA_MAX_BYTES}
        bridle.frame(bridle.MSG_TYPE["fw_data"], 1, bridle.encode_body("fw_data", data))


class LoaderCommands(unittest.TestCase):
    def test_the_loader_answers_only_its_own_block_and_hello(self):
        for name in ("fw_begin", "fw_data", "fw_end", "loader_exit"):
            self.assertTrue(bridle.is_loader_command(bridle.MSG_TYPE[name]), name)
            self.assertFalse(bridle.is_known_command(bridle.MSG_TYPE[name]), name)
        self.assertTrue(bridle.is_known_command(bridle.MSG_TYPE["enter_loader"]))  # the application's command
        self.assertFalse(bridle.is_loader_command(bridle.MSG_TYPE["enter_loader"]))
        self.assertTrue(bridle.is_known_command(bridle.MSG_TYPE["hello"]))
        self.assertTrue(bridle.is_loader_command(bridle.MSG_TYPE["hello"]))

    def test_a_loaders_ready_has_no_mcu_and_no_caps(self):
        ready = {"cmd_seq": 0, "proto_major": bridle.LOADER_PROTO_MAJOR, "proto_minor": bridle.LOADER_REVISION,
                 "info": [{"id": "app_valid", "value": 0}, {"id": "max_reply_ms", "value": 30000}]}
        body = bridle.encode_body("ready", ready)
        self.assertEqual(body, bytes([0, 255, 1, 8, 1, 0, 9, 2, 0x30, 0x75]))
        self.assertEqual(bridle.decode_body("ready", body), ready)

    def test_an_applications_ready_states_loader_link_per_link(self):
        for value in (0, 1):
            fields = {**next(v for v in bridle.POSITIVE if v[0] == "ready_application_with_loader_entry")[4]}
            fields["info"] = [{"id": "loader_link", "value": value} if i["id"] == "loader_link" else i
                              for i in fields["info"]]
            body = bridle.encode_body("ready", fields)
            self.assertTrue(body.endswith(bytes([0x0A, 1, value])))
            self.assertEqual(bridle.decode_body("ready", body), fields)

    def test_trailing_bytes_after_a_loader_message_are_malformed(self):
        header = bridle.image_header_bytes(bridle.EXAMPLE_IMAGE_HEADER)
        with self.assertRaises(ValueError):
            bridle.decode_body("fw_begin", header + b"\x00")
        with self.assertRaises(ValueError):
            bridle.decode_body("fw_end", b"\x00")

    def test_a_wrong_magic_is_malformed(self):
        with self.assertRaises(ValueError):
            bridle.decode_body("enter_loader", b"\x00\x00\x00\x00")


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
