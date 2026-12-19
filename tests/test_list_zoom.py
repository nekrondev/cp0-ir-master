# -*- coding: utf-8 -*-
"""Scrollable lists: the selected row is enlarged, the others keep their size."""
import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("CP0_IR_LANG", "zh")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

try:
    from PIL import ImageDraw
    import cp0_ir_remote as remote
    import irlearn
    HAVE_APP = True
except ImportError:
    HAVE_APP = False


@unittest.skipUnless(HAVE_APP, "needs Pillow and numpy")
class ZoomRowsTest(unittest.TestCase):
    AREAS = ((24, 126, 17, remote.ZOOM_ROW_H) if HAVE_APP else (),
             (41, 126, 17, 26), (26, 126, 20, 28))

    def test_every_selection_in_every_list_size(self):
        for top, bottom, row_h, big_h in self.AREAS:
            room = (bottom - top - big_h) // row_h
            for count in range(0, 40):
                for sel in range(count):
                    rows = remote.zoom_rows(count, sel, top, bottom, row_h, big_h)
                    positions = [pos for pos, _y, _h in rows]
                    self.assertEqual(positions, list(range(positions[0], positions[-1] + 1)))
                    self.assertIn(sel, positions)
                    self.assertEqual(len(rows), min(count, room + 1))
                    self.assertEqual(rows[0][1], top)
                    self.assertLessEqual(rows[-1][1] + rows[-1][2], bottom)
                    for pos, y, h in rows:
                        self.assertEqual(h, big_h if pos == sel else row_h)
                    for (_p, y, h), (_q, y2, _h2) in zip(rows, rows[1:]):
                        self.assertEqual(y + h, y2)
                    # as central as the ends of the list allow
                    above, below = sel - positions[0], positions[-1] - sel
                    if positions[0] > 0 and positions[-1] < count - 1:
                        self.assertLessEqual(abs(above - below), 1)
                self.assertEqual(remote.zoom_rows(count, count + 5, top, bottom, row_h, big_h)[-1:],
                                 remote.zoom_rows(count, count - 1, top, bottom, row_h, big_h)[-1:])


@unittest.skipUnless(HAVE_APP, "needs Pillow and numpy")
class DrawTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = {"XDG_%s_HOME" % k: os.path.join(folder.name, k) for k in ("CONFIG", "DATA", "CACHE")}
        for patcher in (mock.patch.dict(os.environ, env),
                        mock.patch.object(irlearn, "DATA_DIR", folder.name),
                        mock.patch.object(irlearn, "DB_PATH", os.path.join(folder.name, "learned.json")),
                        mock.patch.object(irlearn, "LOG_PATH", os.path.join(folder.name, "learn.log")),
                        mock.patch.object(remote.Job, "start", lambda *a, **k: None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app = remote.App(fb=None, kb=None)

    def sizes(self):
        """Font size of every list label drawn, by label text."""
        seen, real = {}, ImageDraw.ImageDraw.text

        def text(d, xy, value, *args, **kw):
            seen.setdefault(str(value), kw["font"].size)
            return real(d, xy, value, *args, **kw)

        with mock.patch.object(ImageDraw.ImageDraw, "text", text):
            self.app.draw()
        return seen

    def test_types_list_enlarges_only_the_selection(self):
        self.app.devices = [{"deviceid": i, "name": "设备%d" % i} for i in range(12)]
        self.app.open_types("manual")
        for sel in (0, 5, 11):
            self.app.sel = sel
            sizes = self.sizes()
            labels = {str(it["label"]): sizes.get(str(it["label"])) for it in self.app.items}
            drawn = {k: v for k, v in labels.items() if v is not None}
            selected = str(self.app.items[sel]["label"])
            self.assertEqual(drawn.pop(selected), remote.ZOOM_FONT)
            self.assertTrue(drawn)
            self.assertEqual(set(drawn.values()), {12})

    def test_quick_learn_key_list(self):
        keys = [("k%d" % i, "键%d" % i) for i in range(9)]
        self.app.qlearn = {"stage": "pick_key", "keys": keys, "key_sel": 4, "slots": {}}
        self.app.go("quick_learn")
        sizes = self.sizes()
        self.assertGreater(sizes["键4  k4"], 11)
        self.assertEqual(sizes["键3  k3"], 11)
        self.assertEqual(sizes["键5  k5"], 11)


if __name__ == "__main__":
    unittest.main()
