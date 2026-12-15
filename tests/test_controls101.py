"""物理按键边沿与空调状态帧的顺序。所有发射均在设备边界截获。"""
import os as _os
_os.environ.setdefault("CP0_IR_LANG", "zh")  # these tests assert the Chinese source strings
import struct
import threading
import unittest
from unittest.mock import Mock, patch

from test_bugfixes import KEY_CODES, make_bare_app, remote


class KeyEvents(unittest.TestCase):
    def setUp(self):
        self.app = make_bare_app()
        self.app.screen = "groups"
        self.app.items = list(range(80))

    def press(self, key, *values):
        for value in values:
            self.app.on_key(KEY_CODES[key], value)

    def test_home_shows_installed_version(self):
        with patch.object(self.app, "_saved_count", return_value=0), \
                patch.object(self.app, "_header") as header, \
                patch.object(remote, "font"), \
                patch.object(remote, "clip", side_effect=lambda face, text, width: text):
            self.app._draw_home(Mock())
        self.assertIn("1.0.1", header.call_args.args[1])

    def test_parse_press_repeat_release(self):
        packet = b"".join(struct.pack("<qqHHi", 0, 0, remote.EV_KEY, KEY_CODES["X"], v)
                          for v in (1, 2, 0))
        self.assertEqual(remote.parse_events(packet + bytes(24)),
                         [(KEY_CODES["X"], v) for v in (1, 2, 0)])

    def test_independent_taps_never_accelerate(self):
        for _ in range(10):
            self.press("X", 1, 0)
        self.assertEqual(self.app.sel, 10)
        for _ in range(10):  # 兼容只上报按下的注入键盘
            self.press("5", 1)
        self.assertEqual(self.app.sel, 20)

    def test_only_running_hold_accelerates(self):
        self.press("X", 1, *([2] * 8))
        self.assertEqual(self.app.sel, 11)
        self.press("X", 0, 2)
        self.assertEqual(self.app.sel, 11)
        self.press("X", 1)
        self.assertEqual(self.app.sel, 12)

    def test_repeat_does_not_cross_screen_or_confirm_pairing_twice(self):
        self.app.screen = "autotest"
        self.app._autotest_key = Mock()
        self.press("6", 1, 2, 0)
        self.app._autotest_key.assert_called_once_with("6")
        self.press("5", 1)
        self.app.screen = "groups"
        self.press("5", 2, 0)
        self.assertEqual(self.app.sel, 0)

    def test_loading_screen_seven_returns_without_sending_and_cancels(self):
        app = self.app
        app.screen = "remote"
        app._remote_origin = "mylearned"
        app.model = {"id": "old", "name": "旧遥控器"}
        app.ir_keys = app.remote_keys_all = ["power", "mute"]
        app.footer_slots = [("", None)] * 3 + [("静音", "mute"), ("", None)]
        app.job.done = True  # 后台返回但主循环尚未应用结果
        app.send_ir = Mock()
        app.open_my_learned = Mock()
        self.press("R", 1)
        self.assertEqual(app.screen, "remote")
        self.press("7", 1)
        app.send_ir.assert_not_called()
        app.open_my_learned.assert_called_once()
        self.assertFalse(app.job.done)

    def test_failed_model_load_cannot_override_previous_buttons(self):
        app = self.app
        app.model = {"id": "old", "name": "旧遥控器"}
        app.ir_keys = app.remote_keys_all = ["power", "mute"]
        with patch.object(app.job, "start"), patch.object(
                app.job, "take", return_value=("pair", None, "offline")):
            app.open_pair({"kind": "pulse", "keysetids": ["new"]}, test=False)
            app.poll_job()
        self.press("R", 1)
        self.assertEqual(app.screen, "remote")
        self.assertFalse(app.ir_keys or app.remote_keys_all)

    def test_enter_j_power_only_fire_on_press_and_volume_skips_busy(self):
        app = self.app
        app.screen = "remote"
        app.remote_keys_all = ["power", "volume_up", "ok", "up", "down", "left", "right"]
        app.layout_mode, app.footer_slots, app.ir_keys = remote.prepare_remote_view(
            app.remote_keys_all, "电视")
        app.grid_sel = app.ir_keys.index("ok")
        sent = []
        app.send_ir = sent.append
        for name in ("ENTER", "J", "4"):
            self.press(name, 1, 2, 2, 0)
        self.assertEqual(sent, ["ok", "ok", "power"])
        self.press("6", 1, 2)
        app.sending = 1
        self.press("6", 2, 0)
        self.assertEqual(sent[3:], ["volume_up", "volume_up"])


class AirConditionerOrder(unittest.TestCase):
    def setUp(self):
        self.app = make_bare_app()
        self.app.screen = "remote"
        self.app.ac = Mock()
        self.app.ac_state = {"temperature": 25}
        self.sent = []
        self.idle = threading.Event()
        count = self.app._add_sending

        def count_and_signal(delta):
            count(delta)
            if not self.app.sending:
                self.idle.set()

        self.app._add_sending = count_and_signal
        tx = patch.object(remote.miir, "transmit",
                          side_effect=lambda freq, timings: self.sent.append((freq, timings)))
        tx.start()
        self.addCleanup(tx.stop)
        self.addCleanup(self.app.close)

    def test_slow_first_encoding_cannot_overwrite_newer_temperature(self):
        started, release, overtook = threading.Event(), threading.Event(), threading.Event()

        def encode(st, fid):
            if st["temperature"] == 25:
                started.set()
                release.wait(3)
            else:
                overtook.set()
            return [st["temperature"], fid]

        app = self.app
        app.ac.encode.side_effect = encode
        app._ac_send("ac_temp_up")
        try:
            self.assertTrue(started.wait(2))
            app.ac_state["temperature"] = 26
            app._ac_send("ac_temp_up")
            early = overtook.wait(0.12)
        finally:
            release.set()
        self.assertTrue(self.idle.wait(3))
        self.assertEqual(self.sent, [(38000, [25, 3]), (38000, [26, 3])])
        self.assertFalse(early)
        self.assertIn("26", app.toast[0])

    def test_failure_visible_and_worker_can_restart(self):
        app = self.app
        app.ac.encode.side_effect = [ValueError("bad frame"), [100, 200, 100]]
        app._ac_send("ac_mode")
        self.assertTrue(self.idle.wait(3))
        self.assertIn("失败", app.toast[0])
        self.assertEqual(app._ac_status, "失败")
        self.idle.clear()
        app._ac_send("ac_off")
        self.assertTrue(self.idle.wait(3))
        self.assertEqual(self.sent, [(38000, [100, 200, 100])])
        self.assertEqual(app._ac_status, "已发")
        self.assertEqual(app.sending, 0)


if __name__ == "__main__":
    unittest.main()
