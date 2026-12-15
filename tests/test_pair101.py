# -*- coding: utf-8 -*-
"""配对只接受本轮成功发射后的反馈。所有红外收发均为模拟。"""
import os as _os
_os.environ.setdefault("CP0_IR_LANG", "zh")  # these tests assert the Chinese source strings
import unittest
from unittest import mock

from test_bugfixes import KEY_CODES, make_bare_app, remote

WAVE = [9000, 4500, 560, 560, 560, 560, 560]
ALT = [4500, 4500, 600, 1800, 600, 1800, 600]


class PairingTests(unittest.TestCase):
    def setUp(self):
        app = self.app = make_bare_app()
        app.device = {"name": "电视"}
        self.group = {"kind": "pulse", "power": "p", "power_timings": WAVE,
                      "keysetids": ["one"], "frequency": 38000}
        app.groups = [self.group]
        app.open_pair = mock.Mock()
        app._group_items = mock.Mock(return_value=[])
        app.start_autotest()
        self.cands = [{"kid": kid, "freq": 38000, "keys": {"ok": "a", "menu": "b"},
                       "timings": {"ok": WAVE, "menu": ALT}} for kid in ("one", "two")]
        patch = mock.patch.object(remote.miir, "transmit")
        self.send = patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(app.job.cancel)

    def key(self, name):
        self.app.on_key(KEY_CODES[name], 1)

    def emit(self):
        self.key("5")
        self.app.job.wait(2)
        self.app.poll_job()
        self.assertFalse(self.app.autotest["firing"])

    def test_verify_save_text_fits_the_footer(self):
        self.app._wizard_verify(self.cands, self.group)
        self.emit()
        with mock.patch.object(self.app, "_footer") as footer, \
                mock.patch.object(remote, "font"), \
                mock.patch.object(remote, "clip", side_effect=lambda face, text, width: text):
            self.app._draw_autotest(mock.Mock())
        labels = footer.call_args.args[1]
        self.assertIn("保存", labels[2])
        self.assertTrue(all(len(label) <= 3 for label in labels))

    def test_feedback_requires_completed_success_for_current_attempt(self):
        app = self.app
        for name in ("6", "7"):
            self.key(name)
            self.assertEqual(app.screen, "autotest")
            app.open_pair.assert_not_called()
        self.emit()
        self.send.assert_called_once_with(38000, WAVE)
        self.send.side_effect = OSError("busy")
        self.key("5")
        self.key("6")  # 上次成功不算本次成功，完成事件还没处理
        self.key("7")
        app.open_pair.assert_not_called()
        self.assertEqual(app.screen, "autotest")
        app.job.wait(2)
        app.poll_job()
        self.assertIn("busy", app.autotest["err"])
        self.key("6")
        self.key("7")
        app.open_pair.assert_not_called()
        self.assertEqual(app.screen, "autotest")
        self.send.side_effect = None
        self.emit()
        self.key("6")
        app.open_pair.assert_called_once_with(self.group, test=False)
        self.assertTrue(app._auto_save_next)

    def test_group_and_undo_clear_current_feedback(self):
        app = self.app
        app.groups.append(dict(self.group, keysetids=["two"]))
        app.start_autotest()
        self.emit()
        self.key("7")
        self.key("6")
        app.open_pair.assert_not_called()
        self.assertEqual(app.autotest["i"], 1)
        self.emit()
        self.key("4")
        self.key("7")
        self.assertEqual(app.autotest["i"], 0)

    def test_ambiguous_group_must_try_chosen_key_and_confirm_chosen_table(self):
        app = self.app
        self.group["keysetids"].append("two")
        app._wizard_refine_done({"group": self.group, "cands": self.cands})
        app.open_pair.assert_not_called()
        self.assertEqual(app.autotest["stage"], "verify")
        self.key("6")
        app.open_pair.assert_not_called()
        self.emit()
        self.key("4")  # 切换待验证的按键
        self.key("6")
        app.open_pair.assert_not_called()
        self.emit()
        self.send.assert_called_with(38000, ALT)
        self.key("7")  # 当前方案无响应，换下一套
        self.key("6")
        app.open_pair.assert_not_called()
        self.emit()
        self.key("6")
        self.assertEqual(app.open_pair.call_args.args[0]["keysetids"][0], "two")
        self.assertTrue(app._auto_save_next)

    def test_no_loaded_table_and_partial_load_do_not_autosave(self):
        app = self.app
        self.group["keysetids"].append("two")
        app._wizard_refine_done({"group": self.group, "cands": []})
        self.assertFalse(app._auto_save_next)
        self.assertNotEqual(app.screen, "autotest")
        app.match = {"stage": "refine_load", "group": self.group}
        app._match_refine_loaded({"cands": self.cands[:1]})
        self.assertEqual(app.autotest["stage"], "verify")
        self.key("8")
        app.open_pair.assert_not_called()
        self.assertFalse(app._auto_save_next)

    def test_tied_listening_scores_and_skip_use_manual_verification(self):
        app = self.app
        self.group["keysetids"].append("two")
        buckets = [{"cands": [cand], "timings": wave, "freq": 38000}
                   for cand, wave in zip(self.cands, [WAVE, ALT])]
        for action in ("tie", "skip_listen", "skip_emit"):
            app.match = {"stage": "refine_listen", "group": self.group, "cur_key": "ok",
                         "buckets": buckets, "candidates": self.cands, "tested_keys": set()}
            app.go("match")
            if action == "tie":
                with mock.patch.object(remote.irlearn, "frame_score", return_value=0.99):
                    app._match_refine_heard({"timings": WAVE})
            elif action == "skip_listen":
                self.key("6")
            else:
                app.start_autotest()
                app._wizard_refine_done({"group": self.group, "cands": self.cands,
                                         "key": "ok", "buckets": buckets})
                self.key("8")
            app.open_pair.assert_not_called()
            self.assertEqual(app.screen, "autotest")
            self.assertEqual(app.autotest["stage"], "verify")
            self.assertFalse(app._auto_save_next)
            self.key("8")
        self.send.assert_not_called()

    def test_pending_save_cannot_follow_tab_or_escape(self):
        app = self.app
        app.group = dict(self.group, keysetids=["one", "two"])
        app.go("remote")
        app._auto_save_next = True
        with mock.patch.object(app.job, "start") as start, mock.patch.object(app.job, "cancel") as cancel:
            self.key("TAB")
            start.assert_not_called()
            self.key("ESC")
            cancel.assert_called_once()
        self.assertFalse(app._auto_save_next)

    def test_failed_pair_does_not_autosave_next_unrelated_table(self):
        app = self.app
        app._auto_save_next = True
        with mock.patch.object(app.job, "take", return_value=("pair", None, "load failed")):
            app.poll_job()
        self.assertFalse(app._auto_save_next)


if __name__ == "__main__":
    unittest.main()
