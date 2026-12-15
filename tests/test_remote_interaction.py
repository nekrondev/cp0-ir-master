# -*- coding: utf-8 -*-
"""遥控器双套交互、固定布局和发送性能回归，不需要真实硬件。"""
import os as _os
_os.environ.setdefault("CP0_IR_LANG", "zh")  # these tests assert the Chinese source strings
import os
import sys
import types
import unittest

try:
    import PIL  # noqa: F401
    import numpy  # noqa: F401
except ImportError:
    sys.modules.setdefault("numpy", types.ModuleType("numpy"))
    pil = types.ModuleType("PIL")
    pil.Image = types.SimpleNamespace()
    pil.ImageDraw = types.SimpleNamespace()
    pil.ImageFont = types.SimpleNamespace()
    sys.modules["PIL"] = pil
    sys.modules["PIL.Image"] = pil.Image
    sys.modules["PIL.ImageDraw"] = pil.ImageDraw
    sys.modules["PIL.ImageFont"] = pil.ImageFont

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))
import cp0_ir_remote as remote
import irlearn
import miir

KEY_CODES = {name: code for code, name in remote.KEYS.items()}


def fake_app(names):
    app = remote.App.__new__(remote.App)
    app.screen = "remote"
    app.remote_keys_all = list(names)
    app.ir_keys = remote.arrange_remote_keys(names)
    app.grid_sel = remote.default_grid_selection(app.ir_keys)
    app.ac = None
    app.group = None
    app.dirty = False
    app.toast = ("", 0, remote.FG)
    app.sent = []
    app.notices = []
    app.send_ir = app.sent.append
    app.toast_show = lambda text, *args, **kwargs: app.notices.append(text)
    return app


class UnifiedRemoteTests(unittest.TestCase):
    names = ["power", "vol+", "vol-", "mute", "menu", "up", "down", "left",
             "right", "ok", "back", "input", "ch+", "ch-", "play"]

    def test_centered_nine_cell_layout_matches_physical_letters(self):
        keys = remote.arrange_remote_keys(self.names)
        self.assertEqual(remote.GRID_COLS, 3)
        self.assertEqual(keys[:9], ["自定义1", "up", "自定义2", "left", "ok",
                                   "right", "自定义3", "down", "back"])
        for hidden in ("power", "vol+", "vol-", "mute", "menu", "ch+", "ch-"):
            self.assertNotIn(hidden, keys)
        self.assertEqual(keys[9:11], ["input", "play"])

    def test_learned_chinese_names_use_identical_layout(self):
        keys = remote.arrange_remote_keys(
            ["电源", "音量+", "音量-", "静音", "菜单", "上", "下", "左", "右",
             "确定", "返回", "信号源", "频道+", "频道-", "自定义1", "自定义2", "自定义3"])
        self.assertEqual(keys[:9], ["自定义1", "上", "自定义2", "左", "确定",
                                   "右", "自定义3", "下", "返回"])
        self.assertEqual(keys[9], "信号源")
        self.assertNotIn("频道+", keys)
        self.assertNotIn("频道-", keys)

    def test_ubhk_and_j_emit_directly_without_moving_cursor(self):
        app = fake_app(self.names)
        for key, expected in (("U", "up"), ("B", "down"), ("H", "left"),
                              ("K", "right"), ("J", "ok")):
            before = app.grid_sel
            app.on_key(KEY_CODES[key], 1)
            self.assertEqual(app.sent[-1], expected)
            self.assertEqual(app.grid_sel, before)
        self.assertEqual(app.sent, ["up", "down", "left", "right", "ok"])

    def test_fxzc_only_moves_and_enter_activates(self):
        app = fake_app(self.names)
        for key, expected in (("F", 1), ("X", 4), ("Z", 3), ("C", 4)):
            app.on_key(KEY_CODES[key], 1)
            self.assertEqual(app.grid_sel, expected)
            self.assertEqual(app.sent, [])
        app.on_key(KEY_CODES["ENTER"], 1)
        self.assertEqual(app.sent, ["ok"])

    def test_fixed_n_y_i_v_shortcuts(self):
        app = fake_app(self.names + ["自定义1", "自定义2", "自定义3"])
        for key, expected in (("N", "back"), ("Y", "自定义1"),
                              ("I", "自定义2"), ("V", "自定义3")):
            app.on_key(KEY_CODES[key], 1)
            self.assertEqual(app.sent[-1], expected)
        count = len(app.sent)
        app.on_key(KEY_CODES["Y"], 2)
        self.assertEqual(len(app.sent), count)

    def test_unlearned_custom_cell_never_sends_another_code(self):
        app = fake_app(self.names)
        app.on_key(KEY_CODES["Y"], 1)
        self.assertEqual(app.sent, [])
        self.assertTrue(app.notices)
        app.grid_sel = 0
        app.on_key(KEY_CODES["ENTER"], 1)
        self.assertEqual(app.sent, [])
        self.assertEqual(len(app.notices), 2)

    def test_cell_labels_and_hint_describe_the_two_paths(self):
        app = fake_app(self.names)
        for name, badge in (("up", "U"), ("down", "B"), ("left", "H"),
                            ("right", "K"), ("ok", "J"), ("back", "N"),
                            ("自定义1", "Y"), ("自定义2", "I"), ("自定义3", "V")):
            self.assertTrue(app._remote_cell_label(name).endswith(" · " + badge))
        hint = app._remote_hint(1, 0)
        self.assertIn("FXZC", hint)
        self.assertIn("Enter", hint)
        self.assertNotIn("勾", hint)

    def test_footer_still_uses_full_code_table(self):
        app = fake_app(self.names)
        app.on_key(5, 1)
        app.on_key(6, 1)
        app.on_key(7, 1)
        self.assertEqual(app.sent, ["power", "vol-", "vol+"])

    def test_delete_footer_matches_groups_action(self):
        app = fake_app(self.names)
        app.screen = "groups"
        app.items = [{"kind": "learned", "data": "自学·电视 #2"}]
        app.sel = 0
        self.assertEqual(app._footer_labels()[4], "删除")
        app.items = [{"kind": "group", "data": {}}]
        self.assertEqual(app._footer_labels()[4], "")

    def test_learning_guide_removes_channels_and_keeps_three_custom_slots(self):
        self.assertNotIn("自定义", irlearn.TYPE_KEYS)
        for category in ("电视", "电视机顶盒", "卫星电视"):
            keys = irlearn.keys_for(category)
            self.assertNotIn("频道+", keys)
            self.assertNotIn("频道-", keys)
            self.assertEqual(keys[-3:], ["自定义1", "自定义2", "自定义3"])


class TransmitPerformanceTests(unittest.TestCase):
    def test_decoded_timing_is_cached(self):
        calls = []
        original_remote = miir.remote
        original_decrypt = miir.decrypt_pattern
        miir.timing.cache_clear()

        def fake_remote(mid, vendor=None):
            calls.append("remote")
            return {"frequency": 38000, "keys": {"up": "cipher"}, "secret_key": None}

        try:
            miir.remote = fake_remote
            miir.decrypt_pattern = lambda value, key=None: calls.append("decrypt") or [9000, 4500]
            first = miir.timing("model", "up")
            second = miir.timing("model", "up")
            self.assertEqual(first, second)
            self.assertEqual(calls, ["remote", "decrypt"])
        finally:
            miir.remote = original_remote
            miir.decrypt_pattern = original_decrypt
            miir.timing.cache_clear()

    def test_online_transmit_uses_direct_lirc_pulse(self):
        calls = []
        original = irlearn.send_pulses
        try:
            irlearn.send_pulses = lambda timings, carrier, device: calls.append(
                (list(timings), carrier, device)) or True
            self.assertTrue(miir.transmit(38000, [9000, 4500, 560, 560]))
            self.assertEqual(calls, [([9000, 4500, 560, 560], 38000, "/dev/lirc0")])
        finally:
            irlearn.send_pulses = original


if __name__ == "__main__":
    unittest.main()
