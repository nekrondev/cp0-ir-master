# -*- coding: utf-8 -*-
"""单键试发、回放、在线补录和整套自学共用真实 play() 接口。"""
import os as _os
_os.environ.setdefault("CP0_IR_LANG", "zh")  # these tests assert the Chinese source strings
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import ExitStack

from test_bugfixes import make_bare_app, KEY_CODES
import cp0_ir_remote as appmodule
import irlearn
import miir

WAVE = [9000, 4500, 560, 1690, 560, 560, 560, 560, 560]
FREQ = 38000


class InlineThread:
    """同步执行后台任务，避免断言早于发送。"""
    def __init__(self, target, **_):
        self.target = target

    def start(self):
        self.target()


class ReplayTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="irm-replay-")))
        stack.enter_context(patch.dict(os.environ, {"XDG_CONFIG_HOME": str(folder)}))
        stack.enter_context(patch.multiple(
            irlearn, DATA_DIR=str(folder), DB_PATH=str(folder / "learned.json"),
            LOG_PATH=str(folder / "learn.log")))
        stack.enter_context(patch.object(appmodule.threading, "Thread", InlineThread))
        stack.enter_context(patch.object(miir, "timing", side_effect=AssertionError("不应查在线原码")))
        stack.enter_context(patch.object(miir, "transmit", side_effect=AssertionError("不应走原码发射")))
        stack.enter_context(patch.object(miir, "_http_json", side_effect=AssertionError("不应联网")))
        self.sent = []
        # 保留真实 play() 及其入参顺序，在底层设备写入前检查时长和载波。
        def record(timings, carrier=38000, *args, **kwargs):
            self.sent.append((carrier, irlearn._clean_timings(timings)))
            return True
        stack.enter_context(patch.object(irlearn, "send_pulses", side_effect=record))
        self.app = make_bare_app()

    def tearDown(self):
        self.assertEqual(self.sent, [(FREQ, WAVE)], self.app.toast[0])

    def test_1_quick_preview(self):
        self.app.screen = "quick_learn"
        self.app.qlearn = dict(stage="captured", timings=WAVE, freq=FREQ)
        self.app.on_key(KEY_CODES["5"], 1)

    def test_2_single_shortcut(self):
        key = irlearn.store_single("灯光", WAVE, FREQ)
        self.app.screen = "mylearned"
        self.app.items = [dict(kind="single", data=key)]
        self.app.on_key(KEY_CODES["ENTER"], 1)

    def test_3_online_override(self):
        irlearn.store_override("sample", "source", WAVE, FREQ)
        self.app.screen = "remote"
        self.app.model = {"id": "sample", "vendor": "mi"}
        self.app.send_ir("source")

    def test_4_learned_remote_reference(self):
        self.app.learned_remote = "对照组"
        self.app._learned_keys = {"电源": WAVE}
        self.app._learned_freq = FREQ
        self.app.send_ir("电源")


if __name__ == "__main__":
    unittest.main()
