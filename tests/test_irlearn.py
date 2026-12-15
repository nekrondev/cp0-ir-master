# -*- coding: utf-8 -*-
"""红外学习底层回归测试；不需要 GPIO，也不依赖 numpy/Pillow。"""
import os as _os
_os.environ.setdefault("CP0_IR_LANG", "zh")  # these tests assert the Chinese source strings
import os
import struct
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import irlearn


# 来自 Zero 原机 IR Remote 已验证可回放的录音片段（保留真实时序结构）。
ORIGINAL_SAMPLE = """created_at=2026-03-05T02:10:39+08:00
button_role=Power
carrier_hz=38000
raw_us=-90000,-90190,+4043,-3932,+562,-1944,+564,-1957,+556,-1952,+571,-1948,+560,-945,+563,-1953,+560,-947,+560
"""
ORIGINAL_TIMINGS = [
    4043, 3932, 562, 1944, 564, 1957, 556, 1952, 571, 1948, 560,
    945, 563, 1953, 560, 947, 560,
]


class Mode2Tests(unittest.TestCase):
    def test_decodes_original_flag_layout(self):
        self.assertEqual(irlearn.mode2_event(irlearn.LIRC_PULSE | 560),
                         ("pulse", 560))
        self.assertEqual(irlearn.mode2_event(irlearn.LIRC_SPACE | 1945),
                         ("space", 1945))
        self.assertEqual(irlearn.mode2_event(irlearn.LIRC_TIMEOUT | 130000),
                         ("timeout", 130000))
        self.assertEqual(irlearn.mode2_event(irlearn.LIRC_OVERRUN),
                         ("overrun", 0))
        self.assertIsNone(irlearn.mode2_event(irlearn.LIRC_FREQUENCY | 38000))

    def test_unflagged_value_is_space_like_original(self):
        self.assertEqual(irlearn.mode2_event(1945), ("space", 1945))

    def test_ir_ctl_parser_preserves_spaces(self):
        self.assertEqual(irlearn.parse_event("pulse 560"), ("pulse", 560))
        self.assertEqual(irlearn.parse_event("space 1945"), ("space", 1945))
        self.assertEqual(irlearn.parse_event("timeout 130000"), ("space", 130000))
        self.assertIsNone(irlearn.parse_event("scancode = 0x14eb"))

    def test_original_recording_is_golden_sample(self):
        carrier, timings = irlearn.parse_recording_text(ORIGINAL_SAMPLE)
        self.assertEqual(carrier, 38000)
        self.assertEqual(timings, ORIGINAL_TIMINGS)
        self.assertEqual(timings[0], 4043)       # 首个 pulse
        self.assertIn(562, timings[::2])         # 短 pulse 没有丢失
        self.assertEqual(len(timings) % 2, 1)     # 末尾 pulse

    def test_consecutive_events_are_merged(self):
        events = [("space", 90000), ("pulse", 400), ("pulse", 160),
                  ("space", 1900), ("pulse", 560), ("space", 940),
                  ("pulse", 560), ("space", 1900), ("pulse", 560),
                  ("space", 940), ("pulse", 560), ("space", 130000)]
        self.assertEqual(irlearn.to_timings(events),
                         [560, 1900, 560, 940, 560, 1900, 560, 940, 560])


class TransmitTests(unittest.TestCase):
    def test_pulse_write_uses_raw_u32_durations(self):
        writes = []

        def fake_write(_fd, data):
            chunk = bytes(data)
            writes.append(chunk)
            return len(chunk)

        with mock.patch.object(irlearn.os, "open", return_value=7), \
                mock.patch.object(irlearn.os, "close"), \
                mock.patch.object(irlearn.os, "write", side_effect=fake_write), \
                mock.patch.object(irlearn, "_set_u32") as set_u32, \
                mock.patch.object(irlearn, "write_log"):
            self.assertTrue(irlearn.send_pulses(ORIGINAL_TIMINGS, 38000,
                                                device="/dev/test"))

        payload = b"".join(writes)
        self.assertEqual(list(struct.unpack("<%dI" % len(ORIGINAL_TIMINGS), payload)),
                         ORIGINAL_TIMINGS)
        self.assertEqual(set_u32.call_args_list[0].args[1:],
                         (irlearn.LIRC_SET_SEND_MODE, irlearn.LIRC_MODE_PULSE))
        self.assertEqual(set_u32.call_args_list[1].args[1:],
                         (irlearn.LIRC_SET_SEND_CARRIER, 38000))

    def test_play_never_reencodes_nec(self):
        with mock.patch.object(irlearn, "send_pulses", return_value=True) as send:
            self.assertTrue(irlearn.play(38000, ORIGINAL_TIMINGS))
        send.assert_called_once_with(ORIGINAL_TIMINGS, 38000)

    def test_short_or_invalid_waveform_is_not_reported_as_sent(self):
        with self.assertRaises(ValueError):
            irlearn.send_pulses([560, 560, 560], device="/dev/test")
        with self.assertRaises(ValueError):
            irlearn.send_pulses([560, 0, 560, 940, 560], device="/dev/test")


if __name__ == "__main__":
    unittest.main()
