# -*- coding: utf-8 -*-
"""针对 P0/P1 审计缺陷的离线回归测试（不依赖真实硬件与外网）。"""
import os as _os
_os.environ.setdefault("CP0_IR_LANG", "zh")  # these tests assert the Chinese source strings
import base64
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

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
import kkac
import miir

KEY_CODES = {name: code for code, name in remote.KEYS.items()}


def make_bare_app():
    app = remote.App.__new__(remote.App)
    app.fb = None
    app.kb = None
    app.state = {"saved": [], "recent": []}
    app.job = remote.Job()
    app.running = True
    app.dirty = False
    app.toast = ("", 0.0, remote.FG)
    app.screen = "home"
    app.home_sel = 1
    app.flow = "manual"
    app._auto_save_next = False
    app._auto_start_autotest = False
    app._match_pick_brand = False
    app.fallback_sel = 0
    app.match_next_sel = 0
    app.sel = 0
    app.view = 0
    app.items = []
    app.devices = []
    app.brands = []
    app.groups = []
    app.query = ""
    app.searching = False
    app.device = None
    app.brand = None
    app.group = None
    app.keyset_pos = 0
    app.model = None
    app.learned_remote = None
    app._learned_keys = {}
    app._learned_freq = 38000
    app._remote_origin = "types"
    app.ir_keys = []
    app.remote_keys_all = []
    app.ac = None
    app.ac_state = None
    app.freq = 38000
    app.grid_sel = 0
    app.send_lock = threading.Lock()
    app._state_lock = threading.Lock()
    app.sending = 0
    app.hold_key = None
    app.hold_n = 0
    app.error = None
    app.last_frame = None
    return app


class LearnAndNavigationBugfixTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="cp0ir-bugfix-")
        self.orig_db = irlearn.DB_PATH
        self.orig_log = irlearn.LOG_PATH
        self.orig_dir = irlearn.DATA_DIR
        irlearn.DATA_DIR = self.tmpdir
        irlearn.DB_PATH = os.path.join(self.tmpdir, "learned.json")
        irlearn.LOG_PATH = os.path.join(self.tmpdir, "learn.log")

    def tearDown(self):
        irlearn.DATA_DIR = self.orig_dir
        irlearn.DB_PATH = self.orig_db
        irlearn.LOG_PATH = self.orig_log
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_learn_send_succeeds_without_name_or_type_error(self):
        app = make_bare_app()
        app.learn = {"key": "电源", "stage": "captured"}
        played = []
        done = threading.Event()

        def fake_play(freq, timings):
            played.append((freq, list(timings)))
            return True

        orig_toast = app.toast_show

        def track_toast(text, color=remote.FG, secs=2.0):
            orig_toast(text, color, secs)
            done.set()

        app.toast_show = track_toast
        with mock.patch.object(irlearn, "play", side_effect=fake_play):
            app._learn_send([9000, 4500, 560, 560, 560, 560, 560, 560, 560], 38000)
            self.assertTrue(done.wait(2.0))
        time.sleep(0.05)
        self.assertEqual(len(played), 1)
        self.assertIn("已试发：电源", app.toast[0])
        self.assertEqual(app.sending, 0)

    def test_learn_skip_on_last_key_finishes_instead_of_capturing_empty(self):
        app = make_bare_app()
        name = irlearn.new_remote("单反")
        app.LEARN_REMOTE = name
        irlearn.store_key("电源", [9000, 4500, 560, 1690, 560, 560, 560, 560, 560], 38000, name)
        app.learn = {
            "stage": "waiting", "key": "快门", "keys": ["电源", "快门"],
            "skipped": set(), "type": "单反",
        }
        app.screen = "learn"
        with mock.patch.object(app, "learn_capture") as cap:
            app.learn_skip()
        cap.assert_not_called()
        self.assertIsNone(app.learn)
        self.assertEqual(app.screen, "home")
        self.assertIn("学习完成", app.toast[0])

    def test_learn_done_next_key_excludes_current_and_skipped(self):
        app = make_bare_app()
        name = irlearn.new_remote("单反")
        app.LEARN_REMOTE = name
        app.learn = {
            "stage": "waiting", "key": "电源",
            "keys": ["电源", "快门", "自定义1"],
            "skipped": {"快门"}, "type": "单反",
        }
        app._learn_done({"timings": [9000, 4500, 560, 1690, 560, 560, 560, 560, 560]})
        self.assertEqual(app.learn["stage"], "captured")
        self.assertEqual(app.learn["next_key"], "自定义1")

    def test_learn_redo_in_captured_stage_preserves_previous_saved_key(self):
        app = make_bare_app()
        name = irlearn.new_remote("单反")
        app.LEARN_REMOTE = name
        sample = [9000, 4500, 560, 1690, 560, 560, 560, 560, 560]
        irlearn.store_key("电源", sample, 38000, name)
        app.learn = {
            "stage": "captured", "key": "快门", "timings": sample,
            "advance_at": time.time() + 1.0,
            "keys": ["电源", "快门"], "skipped": set(), "type": "单反",
        }
        with mock.patch.object(app, "learn_capture") as cap:
            app.learn_redo()
        cap.assert_called_once()
        self.assertEqual(app.learn["key"], "快门")
        self.assertEqual([k for k, _ in irlearn.remote_keys(name)], ["电源"])

    def test_learn_tick_in_marks_dirty_only_on_integer_second_change(self):
        app = make_bare_app()
        app.learn = {"stage": "waiting", "remain": None}
        app.dirty = False
        app._learn_tick_in(19.9)
        self.assertTrue(app.dirty)
        self.assertEqual(app.learn["remain"], 20)
        app.dirty = False
        app._learn_tick_in(19.8)
        self.assertFalse(app.dirty)
        app._learn_tick_in(18.9)
        self.assertTrue(app.dirty)
        self.assertEqual(app.learn["remain"], 19)

    def test_learned_remote_back_returns_to_mylearned_and_tab_does_not_swap(self):
        app = make_bare_app()
        name = irlearn.new_remote("电视")
        sample = [9000, 4500, 560, 1690, 560, 560, 560, 560, 560]
        irlearn.store_key("电源", sample, 38000, name)
        app.open_my_learned()
        self.assertEqual(app.screen, "mylearned")
        app.open_learned(name)
        self.assertEqual(app.screen, "remote")
        self.assertEqual(app.learned_remote, name)

        with mock.patch.object(app.job, "start") as start_job:
            app.swap_keyset()
        start_job.assert_not_called()
        self.assertIn("没有备用码表", app.toast[0])

        app._back()
        self.assertEqual(app.screen, "mylearned")
        self.assertIsNone(app.learned_remote)

    def test_open_pair_clears_learned_remote(self):
        app = make_bare_app()
        app.learned_remote = "自学·电视 #1"
        app._learned_keys = {"电源": [9000, 4500]}
        with mock.patch.object(app.job, "start"):
            app.open_pair({"kind": "pulse", "keysetids": ["153_5122"], "frequency": 38000})
        self.assertIsNone(app.learned_remote)
        self.assertEqual(app._learned_keys, {})

    def test_build_items_lists_clean_device_categories_without_recent(self):
        app = make_bare_app()
        app.devices = [{"deviceid": 1, "name": "电视"}, {"deviceid": 2, "name": "空调"}]
        app.state = {"saved": [], "recent": [{"mid": "old"}]}
        app._build_items()
        labels = [it["label"] for it in app.items]
        self.assertEqual(labels, ["电视", "空调"])

    def test_job_cancel_stops_lirc_capture_immediately(self):
        r_fd, w_fd = os.pipe()
        closed = threading.Event()
        real_close = os.close

        def track_close(fd):
            real_close(fd)
            if fd == r_fd:
                closed.set()

        job = remote.Job()
        ev = threading.Event()
        try:
            with mock.patch.object(irlearn.os.path, "exists", return_value=True), \
                    mock.patch.object(irlearn.os, "open", return_value=r_fd), \
                    mock.patch.object(irlearn.os, "close", side_effect=track_close), \
                    mock.patch.object(irlearn, "_set_u32"):
                job.start("learn", "等待", lambda: irlearn.capture_auto(15.0, stop_event=ev),
                          stop_event=ev)
                time.sleep(0.08)
                t0 = time.monotonic()
                job.cancel(join_timeout=1.0)
                dt = time.monotonic() - t0
                self.assertTrue(closed.wait(0.5))
                self.assertLess(dt, 0.5)
        finally:
            real_close(w_fd)


class AcAndMatchBugfixTests(unittest.TestCase):
    def _make_ac_app(self):
        # 构造单冷（无制热）且温度不连续（排除 17/19）的空调配置
        key = {
            "1002": "0410000000",
            "1001": "020001020000",
            "1003": "020110020112020114020116",
            "1004": "020200020202",
            "1005": "020300020301",
            "1501": "T&17,19,21,22,23,24,25,26,27,28,29,30|S&2,3",  # 制冷: 16,18,20
            "1502": "NA",  # 不支持制热
            "1503": "T&17,18,19,20,21,22,23,24,25,26,27,28,29,30|S&1,2,3",  # 自动
            "1504": "NA",
            "1505": "NA",
            "300": "9000,4500",
            "301": "560,560",
            "302": "560,1690",
        }
        cfg = kkac.AcConfig(key, "test_ac")
        app = make_bare_app()
        app.screen = "remote"
        app.ac = cfg
        app.ac_state = cfg.initial_state()
        app.ir_keys = list(remote.AC_GRID)
        app.remote_keys_all = list(remote.AC_GRID)
        return app

    def test_ac_non_contiguous_temp_and_unsupported_heat(self):
        app = self._make_ac_app()
        sent = []
        app.send_ir = sent.append
        app.ac_state["mode"] = 0
        app.ac_state["temperature"] = 16
        app._ac_press("ac_temp_up")
        self.assertEqual(app.ac_state["temperature"], 18)
        app._ac_press("ac_temp_up")
        self.assertEqual(app.ac_state["temperature"], 20)
        app._ac_press("ac_temp_down")
        self.assertEqual(app.ac_state["temperature"], 18)

        before = len(sent)
        app._ac_press("ac_heat")
        self.assertEqual(len(sent), before)
        self.assertIn("不支持", app.toast[0])

    def test_ac_remote_direct_keys_trigger_ac_actions(self):
        app = self._make_ac_app()
        sent = []
        app.send_ir = sent.append
        app.toast = ("", 0.0, remote.FG)
        app.on_key(KEY_CODES["Y"], 1)  # 开机
        self.assertEqual(sent[-1], "ac_on")
        self.assertEqual(app.ac_state["power"], 0)
        app.on_key(KEY_CODES["U"], 1)  # 关机
        self.assertEqual(sent[-1], "ac_off")
        self.assertEqual(app.ac_state["power"], 1)
        self.assertNotIn("没有", app.toast[0])

    def test_match_key_relisten_uses_key_4_and_scrolls_8_candidates(self):
        app = make_bare_app()
        app.groups = [{"kind": "pulse", "keysetids": [str(i)]} for i in range(8)]
        app.screen = "match"
        app.match = {"stage": "listen", "cands": [], "err": None, "sel": 0, "view": 0}
        with mock.patch.object(app, "start_automatch") as relisten:
            app._match_key("4")
        relisten.assert_called_once()

        app.match = {
            "stage": "list",
            "cands": [(99 - i, i) for i in range(8)],
            "err": None, "sel": 0, "view": 0,
        }
        for _ in range(7):
            app._match_key("DOWN")
        self.assertEqual(app.match["sel"], 7)
        self.assertGreaterEqual(app.match["view"], 3)


class CryptoAndIrProtocolBugfixTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("openssl"), "openssl required")
    def test_hex_secret_key_with_high_bytes_decrypts_correctly(self):
        key_hex = "fffe808182838485868788898a8b8c8d"  # 16 字节，含 >= 0x80 高字节
        timings = [9000, 4500, 560, 1690, 560, 560]
        payload = gzip.compress(json.dumps(timings).encode("utf-8"))
        pad = (16 - len(payload) % 16) % 16
        padded = payload + b" " * pad
        proc = subprocess.run(
            ["openssl", "enc", "-e", "-aes-128-ecb", "-K", key_hex, "-nopad"],
            input=padded, capture_output=True, check=True,
        )
        encoded = base64.b64encode(proc.stdout).decode("ascii")
        self.assertEqual(miir.decrypt_pattern(encoded, secret_key=key_hex), timings)

    def test_cacheable_response_filters_errors_and_empty_data(self):
        self.assertFalse(miir._cacheable_response({"code": -1, "data": [1]}))
        self.assertFalse(miir._cacheable_response({"code": 0, "data": []}))
        self.assertFalse(miir._cacheable_response({"code": 0, "data": {}}))
        self.assertFalse(miir._cacheable_response({"data": None}))
        self.assertTrue(miir._cacheable_response({"code": 0, "data": [{"deviceid": 1}]}))
        self.assertTrue(miir._cacheable_response({"data": {"tree": {}}}))

    def test_nec_decode_lsb_first_and_checksum(self):
        # 构造标准 NEC 帧：addr=0x04, inv_addr=0xFB, cmd=0x08, inv_cmd=0xF7（LSB-first）
        def encode_nec(b0, b1, b2, b3):
            out = [9000, 4500]
            for byte in (b0, b1, b2, b3):
                for bit in range(8):
                    out.append(560)
                    out.append(1690 if (byte >> bit) & 1 else 560)
            out.append(560)
            return out

        good = encode_nec(0x04, 0xFB, 0x08, 0xF7)
        self.assertEqual(irlearn.nec_decode(good), (0x04, 0x08, False))

        ext = encode_nec(0x04, 0x10, 0x08, 0xF7)
        self.assertEqual(irlearn.nec_decode(ext), (0x04, 0x08, True))

        bad_checksum = encode_nec(0x04, 0xFB, 0x08, 0x08)
        self.assertIsNone(irlearn.nec_decode(bad_checksum))

        # 带两个长按 NEC 重复帧，应能自动裁剪
        with_repeats = good + [40000, 9000, 2250, 560, 96000, 9000, 2250, 560]
        self.assertEqual(irlearn._strip_nec_repeats(with_repeats), good)

    def test_stb_uses_spid_parameter(self):
        called_urls = []

        def fake_http(url, cache_key=None, ttl=0):
            called_urls.append((url, cache_key))
            return {"status": 0, "data": {"tree": {"nodes": [{"level": 1, "index": 1, "keysetids": ["stb_1"]}]}, "others": []}}

        with mock.patch.object(miir, "_http_json", side_effect=fake_http):
            res = miir.brand_tree(2, 417)
        self.assertEqual(len(res["groups"]), 1)
        self.assertIn("spid=417", called_urls[0][0])
        self.assertIn("tree_stb_2_417", called_urls[0][1])


class CategoryAwareRemoteTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="cp0ir-cat-")
        self.orig_db = irlearn.DB_PATH
        self.orig_log = irlearn.LOG_PATH
        self.orig_dir = irlearn.DATA_DIR
        irlearn.DATA_DIR = self.tmpdir
        irlearn.DB_PATH = os.path.join(self.tmpdir, "learned.json")
        irlearn.LOG_PATH = os.path.join(self.tmpdir, "learn.log")

    def tearDown(self):
        irlearn.DATA_DIR = self.orig_dir
        irlearn.DB_PATH = self.orig_db
        irlearn.LOG_PATH = self.orig_log
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_group_items_filters_learned_remotes_by_device_category(self):
        tv_name = irlearn.new_remote("电视")
        box_name = irlearn.new_remote("盒子")
        sample = [9000, 4500, 560, 1690, 560, 560, 560, 560, 560]
        irlearn.store_key("电源", sample, 38000, tv_name)
        irlearn.store_key("电源", sample, 38000, box_name)

        app = make_bare_app()
        app.device = {"deviceid": 12, "name": "盒子"}
        app.groups = [{"kind": "pulse", "keysetids": ["box_1"], "frequency": 38000}]
        items = app._group_items()
        learned_items = [it for it in items if it.get("kind") == "learned"]
        self.assertEqual([it["data"] for it in learned_items], [box_name])
        self.assertNotIn(tv_name, [it["data"] for it in learned_items])

    def test_fan_uses_panel_layout_filters_repeat_and_no_footer_duplication(self):
        # 1) 11 键美的风扇：5 键进底栏，其余 6 键进网格，完全零重复
        fan_11 = ["repeat_code", "fanspeed-", "timer", "temperature_down", "wind_type",
                  "temperature_up", "fanspeed+", "anion", "wind_speed", "power",
                  "shake_wind", "mute"]
        app = make_bare_app()
        app.device = {"deviceid": 6, "name": "风扇"}
        app.brand = {"brandid": 1, "name": "美的"}
        app.group = {"kind": "pulse", "keysetids": ["fan_11"], "frequency": 38000}
        app.groups = [app.group]
        app._apply_table({"names": fan_11, "freq": 38000, "kid": "fan_11", "vendor": "mi"})

        self.assertEqual(app.layout_mode, "panel")
        self.assertNotIn("repeat_code", app.remote_keys_all)
        footer_labels = [lbl for lbl, _k in app.footer_slots]
        footer_keys = {k for _lbl, k in app.footer_slots if k}
        self.assertEqual(footer_labels, ["电源", "风速-", "风速+", "摇头", "定时"])
        # 网格和底栏不能有重复按键（电源绝不能同时出现在 Y 和 4）
        self.assertEqual(set(app.ir_keys) & footer_keys, set())
        self.assertNotIn("power", app.ir_keys)

        sent = []
        app.send_ir = sent.append
        app.screen = "remote"
        app.on_key(KEY_CODES["Y"], 1)   # 第 0 格：wind_speed
        app.on_key(KEY_CODES["4"], 1)   # 底栏 4：power
        app.on_key(KEY_CODES["7"], 1)   # 底栏 7：shake_wind
        self.assertEqual(sent, [app.ir_keys[0], "power", "shake_wind"])

        # 2) 极简 5 键美的风扇：底栏只留 4 电源，其余 4 键进网格，同样零重复
        fan_5 = ["repeat_code", "shake_wind", "wind_type", "timer", "power", "wind_speed"]
        app._apply_table({"names": fan_5, "freq": 38000, "kid": "fan_5", "vendor": "mi"})
        self.assertEqual(app.layout_mode, "panel")
        self.assertEqual([lbl for lbl, _ in app.footer_slots], ["电源", "", "", "", ""])
        self.assertNotIn("power", app.ir_keys)
        self.assertEqual(set(app.ir_keys), {"wind_speed", "wind_type", "shake_wind", "timer"})

    def test_switching_from_fan_to_projector_keeps_ubhk_and_no_power_dup(self):
        # 复现：先开风扇（panel 模式），再切回选投影仪 → 爱普生方案 1
        app = make_bare_app()
        app.category = "风扇"
        app.device = {"deviceid": 10, "name": "投影仪"}
        app.brand = {"brandid": 37, "name": "爱普生"}
        app.group = {"kind": "pulse", "keysetids": ["mx_10_37_2"], "frequency": 38000}
        app.groups = [app.group]
        epson_keys = ["down", "repeat_code", "up", "usb", "power", "vol-",
                      "list", "back", "ok", "vol+", "right", "left"]
        app._apply_table({"names": epson_keys, "freq": 38000, "kid": "mx_10_37_2", "vendor": "mx"})

        self.assertEqual(app.category, "投影仪")
        self.assertEqual(app.layout_mode, "dpad")
        self.assertEqual(app.ir_keys[1], "up")      # U
        self.assertEqual(app.ir_keys[3], "left")    # H
        self.assertEqual(app.ir_keys[4], "ok")      # J
        self.assertEqual(app.ir_keys[5], "right")   # K
        self.assertEqual(app.ir_keys[7], "down")    # B
        self.assertEqual(app.ir_keys[8], "back")    # N
        self.assertNotIn("power", app.ir_keys)      # 电源只在底栏 4，不和网格重复
        self.assertEqual(app.footer_slots[0], ("电源", "power"))

    def test_any_category_with_dpad_keys_uses_ubhk_cross(self):
        # 欧普灯泡方案 2 带 up/down/left/right：方向键也必须落在 U/B/H/K 十字位
        opple_dpad = ["Auxiliary light source", "down", "clr temp+",
                      "Color temperature segment", "Night light", "up",
                      "power", "right", "Bright", "clr temp-", "left"]
        mode, footer, grid = remote.prepare_remote_view(opple_dpad, category="灯泡")
        self.assertEqual(mode, "dpad")
        self.assertEqual(grid[1], "up")
        self.assertEqual(grid[3], "left")
        self.assertEqual(grid[5], "right")
        self.assertEqual(grid[7], "down")
        self.assertNotIn("power", grid)
        self.assertEqual(footer[0], ("电源", "power"))

    def test_huawei_box_keeps_dpad_and_maps_home_on_footer(self):
        box_keys = ["down", "home", "up", "power", "vol-", "back", "ok",
                    "vol+", "right", "pause", "play", "menu", "left"]
        slots = remote.resolve_footer("盒子", box_keys)
        self.assertEqual([lbl for lbl, _ in slots], ["电源", "音量-", "音量+", "主页", "菜单"])
        self.assertEqual([k for _, k in slots], ["power", "vol-", "vol+", "home", "menu"])
        self.assertEqual(remote.resolve_layout_mode("盒子", box_keys), "dpad")

    def test_dvd_purifier_heater_light_slr_and_rice_cooker_profiles(self):
        # DVD: 方向导航 + 播放控制底栏
        dvd_keys = ["up", "down", "left", "right", "ok", "power", "play", "pause", "stop", "eject"]
        self.assertEqual(remote.resolve_layout_mode("DVD", dvd_keys), "dpad")
        self.assertEqual([lbl for lbl, _ in remote.resolve_footer("DVD", dvd_keys)],
                         ["电源", "播放", "暂停", "停止", "出仓"])

        # 空气净化器：过滤 *_r 重复键 + 面板布局 + 零重复
        purifier_keys = ["power", "power_r", "automatic", "automatic_r", "fanspeed-",
                         "fanspeed+", "timer", "TIMER+_r", "TIMER+", "sleep", "night"]
        cleaned = remote.filter_remote_keys(purifier_keys)
        self.assertNotIn("power_r", cleaned)
        self.assertNotIn("automatic_r", cleaned)
        self.assertNotIn("TIMER+_r", cleaned)
        mode, footer, grid = remote.prepare_remote_view(purifier_keys, category="空气净化器")
        self.assertEqual(mode, "panel")
        self.assertEqual([lbl for lbl, _ in footer], ["电源", "风速-", "风速+", "自动", "定时"])
        self.assertEqual(set(grid) & {k for _, k in footer if k}, set())

        # 热水器：面板布局 + 温控底栏
        heater_keys = ["power", "temperature_down", "temperature_up", "mode", "reservation", "Low Power"]
        mode, footer, grid = remote.prepare_remote_view(heater_keys, category="热水器")
        self.assertEqual(mode, "panel")
        self.assertEqual([lbl for lbl, _ in footer], ["电源", "温度-", "温度+", "模式", "预约"])
        self.assertEqual(grid, ["Low Power"])

        # 灯泡（极简 3 键：底栏与网格零重复且不丢键）
        light3 = ["poweron", "Light", "power"]
        mode, footer, grid = remote.prepare_remote_view(light3, category="灯泡")
        self.assertEqual(mode, "panel")
        self.assertEqual(footer[0], ("电源", "power"))
        footer_keys = {k for _, k in footer if k}
        self.assertEqual(set(grid) & footer_keys, set())
        self.assertEqual(set(grid) | footer_keys, set(light3))

        # 单反
        slr_keys = ["shutter", "delay", "play", "menu", "display", "P_NEAR"]
        mode, footer, grid = remote.prepare_remote_view(slr_keys, category="单反")
        self.assertEqual(mode, "panel")
        self.assertEqual([lbl for lbl, _ in footer], ["快门", "延时", "回放", "菜单", "显示"])
        self.assertEqual(grid, ["P_NEAR"])

        # 电饭煲学习引导与底栏
        self.assertIn("电饭煲", irlearn.TYPE_KEYS)
        rc_keys = ["power", "start", "keep_warm", "reservation", "mode", "cancel"]
        mode, footer, grid = remote.prepare_remote_view(rc_keys, category="电饭煲")
        self.assertEqual(mode, "panel")
        self.assertEqual([lbl for lbl, _ in footer], ["电源", "开始", "保温", "预约", "模式"])
        self.assertEqual(grid, ["cancel"])


class HomeDashboardAndFlowsTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="cp0ir-home-")
        self.orig_db = irlearn.DB_PATH
        self.orig_log = irlearn.LOG_PATH
        self.orig_dir = irlearn.DATA_DIR
        self.orig_cfg = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = self.tmpdir
        irlearn.DATA_DIR = self.tmpdir
        irlearn.DB_PATH = os.path.join(self.tmpdir, "learned.json")
        irlearn.LOG_PATH = os.path.join(self.tmpdir, "learn.log")

    def tearDown(self):
        irlearn.DATA_DIR = self.orig_dir
        irlearn.DB_PATH = self.orig_db
        irlearn.LOG_PATH = self.orig_log
        if self.orig_cfg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self.orig_cfg
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_home_dashboard_2x2_navigation_and_direct_keys(self):
        app = make_bare_app()
        app.devices = [{"deviceid": 1, "name": "电视"}]
        app.open_home()
        self.assertEqual(app.screen, "home")
        self.assertEqual(app.home_sel, 1)  # 空库默认高亮「自动试码」

        app.on_key(KEY_CODES["Z"], 1)      # 左 -> 0 (我的遥控器)
        self.assertEqual(app.home_sel, 0)
        app.on_key(KEY_CODES["X"], 1)      # 下 -> 2 (听码匹配)
        self.assertEqual(app.home_sel, 2)
        app.on_key(KEY_CODES["C"], 1)      # 右 -> 3 (学习遥控器)
        self.assertEqual(app.home_sel, 3)

        app.on_key(KEY_CODES["5"], 1)      # 5 键直达自动试码选类目
        self.assertEqual(app.screen, "types")
        self.assertEqual(app.flow, "autotest")

        app.on_key(KEY_CODES["ESC"], 1)    # 返回主界面
        self.assertEqual(app.screen, "home")

        app.on_key(KEY_CODES["6"], 1)      # 6 键直达听码匹配选类目
        self.assertEqual(app.screen, "types")
        self.assertEqual(app.flow, "automatch")

        app.on_key(KEY_CODES["ESC"], 1)
        app.on_key(KEY_CODES["8"], 1)      # 8 键直达手动选类目
        self.assertEqual(app.screen, "types")
        self.assertEqual(app.flow, "manual")

    def test_unified_my_remotes_merges_online_and_learned_and_deletes(self):
        app = make_bare_app()
        app.save_favorite({
            "mid": "tv_1", "label": "海信 电视", "vendor": "mi",
            "brand": "海信", "category": "电视", "sub": "方案 1 · 20 键",
        })
        lname = irlearn.new_remote("风扇")
        irlearn.store_key("电源", [9000, 4500, 560, 1690, 560, 560, 560, 560, 560], 38000, lname)

        app.open_home()
        self.assertEqual(app.home_sel, 0)  # 有收藏时默认高亮「我的遥控器」

        app.open_my_learned()
        self.assertEqual(app.screen, "mylearned")
        self.assertEqual([it["tag"] for it in app.items], ["在线", "自学"])
        self.assertEqual([it["kind"] for it in app.items], ["saved_model", "learned"])

        # 二次确认删除在线收藏
        app.sel = 0
        app.on_key(KEY_CODES["8"], 1)
        self.assertEqual(len(app.state["saved"]), 1)
        app.on_key(KEY_CODES["8"], 1)
        self.assertEqual(len(app.state["saved"]), 0)
        self.assertEqual([it["tag"] for it in app.items], ["自学"])

    def _emit_trial(self, app):
        # 每轮由按 5 发起试发，保留真实后台任务，只替换解密与物理发射。
        with mock.patch.object(miir, "decrypt_pattern", return_value=[9000, 4500, 560]), \
                mock.patch.object(miir, "transmit") as emit:
            app.on_key(KEY_CODES["5"], 1)
            app.job.wait(2)
            app.poll_job()
            emit.assert_called_once()
        self.assertGreater(app.autotest["sent"], 0)

    def test_autotest_lock_autosaves_and_exhaustion_enters_fallback(self):
        app = make_bare_app()
        app.device = {"deviceid": 1, "name": "电视"}
        app.brand = {"brandid": 10, "name": "海信"}
        g = {"kind": "pulse", "keysetids": ["tv_1"], "frequency": 38000, "power": "abc"}
        app.groups = [g]

        # 进入配对向导：绝不自动发码，也不倒计时自动跳走
        app.start_autotest()
        self.assertEqual(app.screen, "autotest")
        self.assertEqual(app.autotest["stage"], "power")
        self.assertEqual(app.autotest["sent"], 0)
        app._autotest_tick()
        self.assertEqual(app.autotest["i"], 0)

        # 点无响应直到耗尽 -> 进入 autotest_fallback 兜底页
        self._emit_trial(app)
        app.on_key(KEY_CODES["7"], 1)
        self.assertEqual(app.screen, "autotest_fallback")

        # 单码表组点 6 有响应 -> 自动保存到「我的遥控器」
        app.start_autotest()
        with mock.patch.object(app, "open_pair"):
            self._emit_trial(app)
            app.on_key(KEY_CODES["6"], 1)
        self.assertTrue(app._auto_save_next)
        app.group = g
        app._apply_table({"names": ["power", "up", "down", "left", "right", "ok"],
                          "freq": 38000, "kid": "tv_1", "vendor": "mi"})
        self.assertFalse(app._auto_save_next)
        self.assertEqual(len(app.state["saved"]), 1)
        self.assertEqual(app.state["saved"][0]["label"], "海信 电视")

    def test_brand_page_instant_jianpin_filter_without_tab(self):
        app = make_bare_app()
        app.device = {"deviceid": 1, "name": "电视"}
        app.brands = [
            {"brandid": 1, "name": "小米"},
            {"brandid": 2, "name": "海信"},
            {"brandid": 3, "name": "海尔"},
            {"brandid": 4, "name": "TCL"},
        ]
        app.screen = "brands"
        app.items = app._brand_items()

        # 不按 TAB，直接按 H 立即筛出 H 开头品牌
        app.on_key(KEY_CODES["H"], 1)
        self.assertEqual(app.query, "h")
        self.assertEqual([it["label"] for it in app.items], ["海信", "海尔"])

        # 再按 X 精准缩到海信
        app.on_key(KEY_CODES["X"], 1)
        self.assertEqual(app.query, "hx")
        self.assertEqual([it["label"] for it in app.items], ["海信"])

        # 退格删字 -> 回到 h
        app.on_key(KEY_CODES["BACKSPACE"], 1)
        self.assertEqual(app.query, "h")

        # 按 8 一键清空
        app.on_key(KEY_CODES["8"], 1)
        self.assertEqual(app.query, "")
        self.assertEqual(len(app.items), 4)

        # 直接按 T -> 命中 TCL
        app.on_key(KEY_CODES["T"], 1)
        self.assertEqual([it["label"] for it in app.items], ["TCL"])

    def test_dynamic_multi_key_pruning_wizard_and_undo(self):
        # 构造 3 套共用同一电源码但 ok/menu 波形不同的候选码表
        w_ok_a = [9000, 4500, 560, 560, 560, 560, 560, 560, 560]
        w_ok_b = [4000, 4000, 500, 2000, 500, 2000, 500, 1000, 500]
        w_menu_1 = [9000, 4500, 560, 1690, 560, 560, 560, 1690, 560]
        w_menu_2 = [4500, 4500, 600, 1800, 600, 1800, 600, 600, 600]
        cands = [
            {"kid": "c1", "vendor": "mi", "freq": 38000,
             "keys": {"ok": "a", "menu": "m1"}, "timings": {"ok": w_ok_a, "menu": w_menu_1}},
            {"kid": "c2", "vendor": "mi", "freq": 38000,
             "keys": {"ok": "a", "menu": "m2"}, "timings": {"ok": w_ok_a, "menu": w_menu_2}},
            {"kid": "c3", "vendor": "mi", "freq": 38000,
             "keys": {"ok": "b", "menu": "m1"}, "timings": {"ok": w_ok_b, "menu": w_menu_1}},
        ]
        k, buckets = remote.pick_distinguishing_key(cands, category="电视", tested_keys=())
        self.assertEqual(k, "ok")
        self.assertEqual(len(buckets), 2)
        self.assertEqual(len(buckets[0]["cands"]), 2)  # c1, c2
        self.assertEqual(len(buckets[1]["cands"]), 1)  # c3

        app = make_bare_app()
        app.device = {"deviceid": 1, "name": "电视"}
        app.brand = {"brandid": 28, "name": "TCL"}
        g = {"kind": "pulse", "keysetids": ["c1", "c2", "c3"], "frequency": 38000, "power": "p"}
        app.groups = [g]
        app.start_autotest()
        app._wizard_refine_done({"group": g, "cands": cands, "key": k, "buckets": buckets})
        self.assertEqual(app.autotest["stage"], "refine")
        self.assertEqual(app.autotest["cur_key"], "ok")

        # 选第 1 个 ok 桶有响应 -> 候选缩为 [c1, c2]，自动切下一个区分键 menu
        self._emit_trial(app)
        app.on_key(KEY_CODES["6"], 1)
        self.assertEqual(app.autotest["stage"], "refine")
        self.assertEqual(app.autotest["cur_key"], "menu")
        self.assertEqual([c["kid"] for c in app.autotest["candidates"]], ["c1", "c2"])

        # 按 4 上一步 -> 撤回到 ok 这一步
        app.on_key(KEY_CODES["4"], 1)
        self.assertEqual(app.autotest["cur_key"], "ok")

        # 再进 menu，点 7 无响应切第 2 个 menu 桶，点 6 有响应 -> 精准锁定 c2！
        self._emit_trial(app)
        app.on_key(KEY_CODES["6"], 1)
        self._emit_trial(app)
        app.on_key(KEY_CODES["7"], 1)
        self.assertEqual(app.autotest["bucket_idx"], 1)
        picked = []
        app.open_pair = lambda grp, test=True: picked.append(grp["keysetids"][0])
        self._emit_trial(app)
        app.on_key(KEY_CODES["6"], 1)
        self.assertEqual(picked, ["c2"])
        self.assertTrue(app._auto_save_next)

    def test_automatch_cache_miss_preserves_waveform_and_hands_off_to_learn(self):
        app = make_bare_app()
        app.device = {"deviceid": 1, "name": "电视"}
        sample = [9000, 4500, 560, 1690, 560, 560, 560, 560, 560]
        app.match = {"stage": "listen", "cands": [], "err": None, "sel": 0,
                     "view": 0, "mode": "category", "timings": None, "desc": ""}
        app._match_done({"err": None, "cands": [], "desc": "9 段",
                         "timings": sample, "need_brand": True})
        self.assertEqual(app.screen, "match_next")
        self.assertEqual(app.match["timings"], sample)

        # 选第 3 项「改用学习遥控器」：直接带入电源键并跳到下一键
        app.match_next_sel = 2
        with mock.patch.object(app, "learn_capture"):
            app._match_next_key("ENTER", 1)
        self.assertEqual(app.screen, "learn")
        self.assertEqual(app.learn["key"], "上")
        saved_keys = dict(irlearn.remote_keys(app.LEARN_REMOTE))
        self.assertIn("电源", saved_keys)

    def test_draw_all_redesigned_screens_without_error(self):
        if not hasattr(remote.Image, "new"):
            self.skipTest("Pillow unavailable")
        app = make_bare_app()
        app.devices = [{"deviceid": 1, "name": "电视"}]
        app.device = app.devices[0]
        app.brand = {"brandid": 1, "name": "海信"}
        app.groups = [{"kind": "pulse", "keysetids": ["1"], "frequency": 38000}]
        app.match = {"stage": "listen", "cands": [], "err": None, "sel": 0,
                     "view": 0, "mode": "category", "timings": [9000, 4500], "remain": 12}
        app._save_pending = {
            "entry": {"mid": "xm_1_231", "label": "TCL 电视", "brand": "TCL", "category": "电视"},
            "conflict": {"mid": "xm_1_6621", "label": "TCL 电视", "brand": "TCL", "category": "电视"},
            "sel": 0,
        }
        app._rename_ctx = {
            "item": {"kind": "saved_model", "label": "TCL 电视", "data": {"id": "xm_1_231"}},
            "room_idx": 0, "base": "TCL 电视", "custom": "", "return_screen": "mylearned",
        }
        app.qlearn = {
            "stage": "dest", "timings": [9000, 4500, 560, 560, 560, 560, 560, 560, 560],
            "freq": 38000, "desc": "NEC · 9段", "remain": None, "err": None,
            "dest_sel": 0, "label_idx": 0, "custom": "", "remotes": [], "rem_sel": 0,
            "keys": [], "key_sel": 0,
        }
        for scr in ("home", "types", "match", "match_next", "autotest_fallback",
                    "save_confirm", "rename_item", "quick_learn"):
            app.screen = scr
            app.draw()
            self.assertIsNotNone(app.last_frame)

    def test_my_remotes_tabs_dedup_save_confirm_and_rename(self):
        app = make_bare_app()
        sample = [9000, 4500, 560, 1690, 560, 560, 560, 560, 560]
        app._request_save_favorite({
            "mid": "xm_1_231", "label": "TCL 电视", "brand": "TCL",
            "category": "电视", "keys": 30, "sub": "#231 · 30键",
        })
        app._request_save_favorite({
            "mid": "xm_2_99", "label": "格力 空调", "brand": "格力",
            "category": "空调", "kind": "state", "sub": "#99 · 空调",
        })
        irlearn.store_single("窗帘开", sample, 38000)

        # 同品牌同类目但不同 mid 触发防重复确认页
        app._request_save_favorite({
            "mid": "xm_1_6621", "label": "TCL 电视", "brand": "TCL",
            "category": "电视", "keys": 28, "sub": "#6621 · 28键",
        })
        self.assertEqual(app.screen, "save_confirm")
        # 选第 0 项「覆盖旧的」
        app._save_confirm_key("ENTER", 1)
        mids = [r["mid"] for r in app.state["saved"]]
        self.assertIn("xm_1_6621", mids)
        self.assertNotIn("xm_1_231", mids)

        # 我的遥控器动态类目 Tab：全部 / 电视 / 空调 / 单键
        app.open_my_learned()
        self.assertEqual(app.screen, "mylearned")
        self.assertEqual(app.my_tabs, ["全部", "电视", "空调", "单键"])
        app._my_switch_tab(1)
        self.assertEqual([it["label"] for it in app.items], ["TCL 电视"])

        # 按 7 给选中的 TCL 电视打「客厅」前缀
        app._open_rename_item()
        self.assertEqual(app.screen, "rename_item")
        app._rename_ctx["room_idx"] = 0  # 客厅
        app._rename_key("ENTER", 1)
        self.assertEqual(app.screen, "mylearned")
        self.assertEqual(app.items[0]["label"], "客厅·TCL 电视")

        # 同一 mid 再次配对时，原地更新并保留用户自定义的房间名
        app._request_save_favorite({
            "mid": "xm_1_6621", "label": "TCL 电视", "brand": "TCL",
            "category": "电视", "keys": 35, "sub": "#6621 · 35键",
        })
        saved_tcl = [r for r in app.state["saved"] if r["mid"] == "xm_1_6621"][0]
        self.assertEqual(saved_tcl["label"], "客厅·TCL 电视")
        self.assertEqual(saved_tcl["keys"], 35)

    def test_types_page_top_search_bar_preserves_categories_and_finds_hot_brands(self):
        app = make_bare_app()
        app.devices = [
            {"deviceid": 1, "name": "电视"},
            {"deviceid": 2, "name": "空调"},
            {"deviceid": 5, "name": "风扇"},
        ]
        app.open_types("autotest")
        # 默认保留全部类目
        self.assertEqual([it["label"] for it in app.items], ["电视", "空调", "风扇"])
        # 直接输入 tcl 搜出热门品牌直达项
        for ch in ("T", "C", "L"):
            app._key_types(ch, 1)
        labels = [it["label"] for it in app.items]
        self.assertTrue(any("TCL · 电视" == x for x in labels))
        self.assertTrue(any("TCL · 空调" == x for x in labels))
        # ESC 清空后恢复完整类目列表
        app._key_types("ESC", 1)
        self.assertEqual([it["label"] for it in app.items], ["电视", "空调", "风扇"])
        # 输入 kt 搜出类目「空调」
        for ch in ("K", "T"):
            app._key_types(ch, 1)
        self.assertEqual(app.items[0]["kind"], "device")
        self.assertEqual(app.items[0]["label"], "空调")

    def test_match_pick_multi_kid_group_runs_listen_refine_and_can_switch_to_emit(self):
        app = make_bare_app()
        app.device = {"deviceid": 1, "name": "电视"}
        app.category = "电视"
        app.brand = {"brandid": 1, "name": "TCL"}
        grp = {"kind": "pulse", "frequency": 38000, "power": "P", "keysetids": ["c1", "c2"]}
        app.groups = [grp]
        app.match = {"stage": "list", "cands": [(98, 0, grp, app.brand, [grp])], "sel": 0, "view": 0}
        with mock.patch.object(app.job, "start") as start_mock:
            app._match_pick()
        self.assertEqual(app.match["stage"], "refine_load")
        self.assertEqual(start_mock.call_args[0][0], "match_refine_load")

        # 模拟拉取完 2 套候选（ok 键波形不同），进入 refine_listen
        ok_a = [9000, 4500, 560, 1690, 560, 560, 560, 560, 560]
        ok_b = [9000, 4500, 560, 560, 560, 1690, 560, 1690, 560]
        cands = [
            {"kid": "c1", "vendor": "v", "freq": 38000, "keys": {"ok": "OK_A"}, "timings": {"ok": ok_a}},
            {"kid": "c2", "vendor": "v", "freq": 38000, "keys": {"ok": "OK_B"}, "timings": {"ok": ok_b}},
        ]
        with mock.patch.object(app.job, "start"):
            app._match_refine_loaded({"cands": cands, "group": grp})
        self.assertEqual(app.match["stage"], "refine_listen")
        self.assertEqual(app.match["cur_key"], "ok")

        # 测试听到 ok_b 波形时精准剪枝并锁定 c2
        picked = []
        with mock.patch.object(app, "_wizard_finish_candidate",
                               side_effect=lambda cand, g=None: picked.append(cand["kid"])):
            app._match_refine_heard({"timings": ok_b})
        self.assertEqual(picked, ["c2"])

        # 再测试按 5 一键切到发射精筛（原遥控器按键失灵兜底）
        app.match = {"stage": "refine_listen", "mode": "refine", "group": grp,
                     "candidates": cands, "tested_keys": set(), "cur_key": "ok", "buckets": []}
        app._match_key("5")
        self.assertEqual(app.screen, "autotest")
        self.assertEqual(app.autotest["stage"], "refine")
        self.assertEqual(app.autotest["cur_key"], "ok")

    def test_quick_learn_single_key_and_online_override(self):
        app = make_bare_app()
        sample = [9000, 4500, 560, 1690, 560, 560, 560, 560, 560]
        app.save_favorite({
            "mid": "xm_1_231", "label": "TCL 电视", "brand": "TCL",
            "category": "电视", "keys": 20, "sub": "#231 · 20键",
        })
        with mock.patch.object(app, "_qlearn_capture"):
            app.start_quick_learn()
        app._qlearn_done({"timings": sample})
        self.assertEqual(app.qlearn["stage"], "captured")
        # 选去向 -> 存为快捷单键 -> 保存「开关」
        app._qlearn_key("ENTER", 1)
        self.assertEqual(app.qlearn["stage"], "dest")
        app._qlearn_key("ENTER", 1)
        self.assertEqual(app.qlearn["stage"], "name_single")
        app._qlearn_key("ENTER", 1)
        self.assertEqual(app.screen, "mylearned")
        self.assertTrue(any(it.get("kind") == "single" and it["label"] == "开关" for it in app.items))

        # 测试给在线遥控器单键补录覆盖波形，并验证 send_ir 优先走补录波形
        irlearn.store_override("xm_1_231", "source", sample, 38000)
        freq, timings = irlearn.get_override("xm_1_231", "source")
        self.assertEqual(freq, 38000)
        self.assertEqual(len(timings), len(sample))

    def test_corrupted_state_and_learned_db_recover_from_bak(self):
        sample = [9000, 4500, 560, 1690, 560, 560, 560, 560, 560]
        # 1) learned.json 两次保存产生 .bak，破坏主文件后应自动从 .bak 恢复并保留 .corrupt
        irlearn.store_single("窗帘开", sample, 38000)
        irlearn.store_single("窗帘关", sample, 38000)
        self.assertTrue(os.path.exists(irlearn.DB_PATH + ".bak"))
        with open(irlearn.DB_PATH, "w", encoding="utf-8") as fh:
            fh.write("{broken json")
        db = irlearn.load_db()
        self.assertIn("窗帘开", db.get("singles") or {})
        self.assertTrue(os.path.exists(irlearn.DB_PATH + ".corrupt"))

        # 2) state.json 同样支持 .bak 恢复并保留 .corrupt
        remote.save_state({"saved": [{"mid": "xm_1_231", "label": "客厅电视"}], "recent": []})
        remote.save_state({"saved": [{"mid": "xm_1_231", "label": "客厅电视"}, {"mid": "xm_2_1", "label": "空调"}], "recent": []})
        st_path = remote.state_path()
        self.assertTrue(os.path.exists(st_path + ".bak"))
        with open(st_path, "w", encoding="utf-8") as fh:
            fh.write("not-json")
        recovered = remote.load_state()
        self.assertEqual(recovered["saved"][0]["mid"], "xm_1_231")
        self.assertTrue(os.path.exists(st_path + ".corrupt"))


if __name__ == "__main__":
    unittest.main()
