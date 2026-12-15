"""本地模拟红外学习与在线遥控器补录，所有录制和发射都由替身接管。"""
import os as _os
_os.environ.setdefault("CP0_IR_LANG", "zh")  # these tests assert the Chinese source strings
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from test_bugfixes import KEY_CODES, make_bare_app, irlearn, miir, remote


WAVE = [9000, 4500, 560, 1690, 560, 560, 560, 560, 560]


class LearningTests(unittest.TestCase):
    def setUp(self):
        ctx = ExitStack()
        self.addCleanup(ctx.close)
        tmp = Path(ctx.enter_context(tempfile.TemporaryDirectory()))
        ctx.enter_context(patch.multiple(irlearn, DB_PATH=str(tmp / "learned.json"),
                                         LOG_PATH=str(tmp / "learn.log")))
        self.app = make_bare_app()
        self.start = ctx.enter_context(patch.object(self.app.job, "start"))
        ctx.enter_context(patch.object(miir, "_http_json", side_effect=AssertionError("offline")))
        self.play = ctx.enter_context(patch.object(irlearn, "play"))
        self.original = ctx.enter_context(patch.object(miir, "timing", return_value=(38000, WAVE)))
        ctx.enter_context(patch.object(miir, "transmit"))

    def press(self, *names):
        for name in names:
            self.app.on_key(KEY_CODES[name], 1)

    def online(self, names):
        self.app.screen = "remote"
        self.app.device = {"name": "电视"}
        self.app._apply_table(dict(kid="tv", vendor="mi", names=names, freq=38000))

    def test_legacy_override_only_if_target_unambiguous(self):
        irlearn.store_override("tv", "vol+", WAVE)
        irlearn.store_override("tv", "source", WAVE)
        self.online(["volume_up", "input"])
        with patch.object(remote.threading, "Thread") as thread:
            thread.side_effect = lambda target, **kw: type("Worker", (), {"start": staticmethod(target)})
            self.press("6")
            self.app.send_ir("input")
            self.assertEqual(self.play.call_count, 2)
            self.original.assert_not_called()
            self.online(["volume_up", "volup", "input", "source"])
            self.press("6")
            self.app.send_ir("input")
            self.assertEqual(self.original.call_count, 2)
            self.app.send_ir("source")
            self.assertEqual(self.play.call_count, 3)

    def test_pick_cached_raw_key_and_restore_on_panel(self):
        self.app.state["saved"] = [dict(mid="tv", label="电视", vendor="mi", category="电视")]
        self.app.start_quick_learn()
        self.app._qlearn_done({"timings": WAVE})
        table = {"keys": dict.fromkeys(["volume_up", "input", "custom", "input_r", "repeat_code"], "x")}
        with patch.object(miir, "cached_remote", return_value=table, create=True) as cached:
            self.press("6", "5", "6", "6")
            cached.assert_called_once_with("tv", "mi")
        names = [k for k, label in self.app.qlearn["keys"]]
        self.assertCountEqual(names, ["volume_up", "input", "custom"])
        self.app.qlearn["key_sel"] = names.index("volume_up")
        self.press("6")
        self.assertEqual(irlearn.get_override("tv", "volume_up")[1], WAVE)
        self.online(names)
        self.press("R")
        self.assertEqual(self.app.screen, "quick_learn")
        self.app.qlearn["key_sel"] = [k for k, label in self.app.qlearn["keys"]].index("volume_up")
        self.press("8")
        self.assertIn("volume_up", irlearn.list_overrides("tv"))
        self.press("6")
        self.assertEqual(irlearn.list_overrides("tv"), {})
        self.assertEqual(self.app.screen, "remote")

    def test_pick_missing_or_state_table_keeps_signal(self):
        self.app.state["saved"] = [dict(mid="tv", label="电视")]
        self.app.start_quick_learn()
        self.app._qlearn_done({"timings": WAVE})
        self.press("6", "5", "6")
        for table in (None, {"type": 2, "keys": {"1002": "cfg"}}, {"keys": {"repeat_code": "x"}}):
            with patch.object(miir, "cached_remote", return_value=table, create=True):
                self.press("6")
                self.assertEqual(self.app.qlearn["stage"], "pick_remote")
                self.assertEqual(self.app.qlearn["timings"], WAVE)

    def test_panel_capture_preview_retry_replace_and_restore_legacy(self):
        self.online(["mute", "input", "up", "down"])
        irlearn.store_override("tv", "source", WAVE)
        self.app.grid_sel = self.app.ir_keys.index("input")
        self.press("R")
        self.assertEqual(self.app.screen, "quick_learn")
        self.press("6")
        self.assertEqual(self.app.qlearn["stage"], "waiting")
        self.app._qlearn_done({"timings": WAVE})
        with patch.object(self.app, "_qlearn_test_send") as preview:
            self.press("5")
            preview.assert_called_once()
        with patch.object(irlearn, "save_db", side_effect=OSError("disk full")):
            self.press("6")
            self.assertEqual(self.app.qlearn["timings"], WAVE)
            self.assertEqual(self.app.qlearn["stage"], "captured")
        self.press("6")
        self.assertEqual(self.app.screen, "remote")
        self.assertEqual(set(irlearn.list_overrides("tv")), {"input"})
        self.press("R", "8", "6")
        self.assertEqual(irlearn.list_overrides("tv"), {})

    def test_timeout_stops_at_seven_then_explicit_resume(self):
        self.app.start_learn("电视")
        for i in range(7):
            self.app._learn_done(None, "timeout" if i % 2 else None)
        self.assertEqual(self.start.call_count, 7)
        self.assertEqual(self.app.learn["stage"], "paused")
        self.press("4")
        self.assertEqual(self.start.call_count, 8)
        self.assertEqual(self.app.learn["stage"], "waiting")
        self.assertEqual(self.app.learn["retries"], 0)

    def test_quick_timeout_shows_stopped_and_retries(self):
        self.app.start_quick_learn()
        self.app._qlearn_done(None)
        self.assertEqual(self.app.qlearn["stage"], "paused")
        self.press("4")
        self.assertEqual(self.start.call_count, 2)

    def test_autosave_failure_freezes_wave_then_continues(self):
        self.app.start_learn("电视")
        self.app._learn_done({"timings": WAVE})
        self.app.learn["advance_at"] = 1
        with patch.object(irlearn, "store_key", side_effect=OSError("disk full")):
            self.app._learn_tick()
            self.app._learn_tick()
            self.assertEqual(self.app.learn["timings"], WAVE)
            self.assertEqual(self.app.learn["stage"], "save_failed")
            self.assertEqual(self.start.call_count, 1)
        self.press("6")
        self.assertEqual(self.start.call_count, 2)
        self.assertEqual(self.app.learn["key"], "上")
        self.assertEqual(irlearn.remote_keys(self.app.LEARN_REMOTE), [("电源", WAVE)])

    def test_finish_write_failure_keeps_current_signal(self):
        self.app.start_learn("电视")
        self.app._learn_done({"timings": WAVE})
        with patch.object(irlearn, "store_key", side_effect=OSError("disk full")):
            self.press("6")
            self.assertEqual(self.app.screen, "learn")
            self.assertEqual(self.app.learn["timings"], WAVE)
        self.press("6")
        self.assertEqual(self.app.screen, "home")
        self.assertEqual(irlearn.remote_keys(self.app.LEARN_REMOTE), [("电源", WAVE)])

    def test_resume_same_remote_skips_existing_keys_redo_preserves_old_wave(self):
        name = irlearn.new_remote("单反")
        irlearn.store_key("快门", WAVE, name=name)
        self.app.open_my_learned()
        self.press("R")
        self.assertEqual(self.app.screen, "learn")
        self.assertEqual(self.app.learn["key"], "延时")
        self.assertEqual(self.app.LEARN_REMOTE, name)
        self.press("7", "8")
        self.assertEqual(irlearn.remote_keys(name), [("快门", WAVE)])
        self.app.open_learned(name)
        self.press("R")
        self.assertEqual(self.app.learn["key"], "延时")
        self.assertEqual(len(irlearn.list_learned()), 1)

    def test_first_key_failure_never_falls_back_to_previous_remote(self):
        name = irlearn.new_remote("电视")
        self.app.LEARN_REMOTE = name
        with patch.object(irlearn, "new_remote", side_effect=OSError("full")):
            self.app.start_learn("电视", pre_power=WAVE)
        self.assertEqual(irlearn.remote_keys(name), [])
        self.start.assert_not_called()
        with patch.object(irlearn, "store_key", side_effect=OSError("full")):
            self.app.start_learn("电视", pre_power=WAVE)
            self.assertEqual(self.app.learn["stage"], "save_failed")
            self.assertEqual(self.app.learn["timings"], WAVE)

    def test_override_picker_shares_real_panel_slots_and_excludes_hidden_aliases(self):
        self.online(["vol+", "volume_up", "up", "down", "ch+"])
        self.press("R")
        self.assertCountEqual([k for k, _ in self.app.qlearn["keys"]], ["vol+", "up", "down"])
        self.assertIn("volume_up", self.app.qlearn["key_names"])
        self.press("7")
        self.app.start_quick_learn()
        self.app._qlearn_done({"timings": WAVE})
        self.app.state["saved"] = [dict(mid="tv", label="电视", category="电视")]
        table = {"keys": {"power": "x", "volume_up": "x"}}
        with patch.object(miir, "cached_remote", return_value=table, create=True):
            self.press("6", "5", "6", "6")
        self.assertEqual(self.app.qlearn["slots"], {"power": "4"})
