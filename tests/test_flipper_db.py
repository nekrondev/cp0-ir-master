# -*- coding: utf-8 -*-
"""Key-ID match against the offline Flipper collection."""
import os
import random
import sys
import threading
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_flipper_ir as base
import flipper_db
import flipper_ir
import irlearn

PROTOCOL_SAMPLES = (("NEC", 4, 8), ("NECext", 0x87EE, 0xA05D), ("NEC42", 0x1234, 0xA5), ("Samsung32", 7, 2),
                    ("RC5", 5, 0x35), ("RC5X", 5, 0x35), ("RC6", 0x27, 0x0C), ("SIRC", 1, 0x15),
                    ("SIRC15", 0x97, 0x15), ("SIRC20", 0x1A97, 0x15), ("Kaseikyo", 0x00200280, 0x3D0),
                    ("RCA", 0xF, 0x2A), ("Pioneer", 0xA5, 0x1C))


def received(wave, rng):
    """What a demodulating receiver makes of it: longer marks, shorter spaces, jitter."""
    bias = rng.randint(-40, 110)
    return [int(us + (bias if i % 2 == 0 else -bias) + rng.gauss(0, 20)) for i, us in enumerate(wave)]


def ir_file(*keys):
    text = "Filetype: IR signals file\nVersion: 1\n"
    for name, protocol, address, command in keys:
        text += "#\nname: %s\ntype: parsed\nprotocol: %s\naddress: %s\ncommand: %s\n" % (
            name, protocol, address.to_bytes(4, "little").hex(" "), command.to_bytes(4, "little").hex(" "))
    return text


SAMSUNG = [("Power", "Samsung32", 7, 2), ("Vol_up", "Samsung32", 7, 7), ("Source", "Samsung32", 7, 1)]
COLLECTION = {
    "TVs/Samsung/Samsung_A.ir": ir_file(*SAMSUNG, ("Netflix", "Samsung32", 7, 243)),
    "TVs/Samsung/Samsung_B.ir": ir_file(*SAMSUNG),
    "_Converted_/CSV/S/Samsung/TV/7_7.ir": ir_file(*SAMSUNG),
    "TVs/LG/LG_C1.ir": ir_file(("Power", "NEC", 4, 8), ("Vol_up", "NEC", 4, 2)),
    "Fans/Dyson/AM07.ir": ir_file(("Power", "RC5", 5, 12)),
    "README.md": "no remote",
}


class SignatureTest(unittest.TestCase):
    def test_received_signals_keep_their_key(self):
        rng, seen = random.Random(5), set()
        for protocol, address, command in PROTOCOL_SAMPLES:
            for toggle in (0, 1):
                wave = flipper_ir.encode(protocol, address, command, toggle)[1]
                key = flipper_db.signature(wave)
                seen.add(key[0])
                for _ in range(40):
                    heard = flipper_db.signature(received(wave, rng))
                    self.assertIsNotNone(heard, protocol)
                    self.assertEqual(heard[0], key[0], protocol)
        self.assertEqual(len(seen), len(PROTOCOL_SAMPLES))      # toggle ignored, codes distinct

    def test_every_rc5_and_rc6_code_is_distinct(self):
        for protocol, size in (("RC5", 64), ("RC6", 256)):
            keys = {flipper_db.signature(flipper_ir.encode(protocol, 3, c)[1])[0] for c in range(size)}
            self.assertEqual(len(keys), size)

    def test_noise_has_no_key(self):
        for wave in ([], [500] * 5, [500] * 41, [9000, 2250, 560]):
            self.assertIsNone(flipper_db.signature(wave))


@unittest.skipUnless(base.HAVE_APP, "needs Pillow and numpy")
class FlipperMatchTest(unittest.TestCase):
    press = base.AppTest.press
    write = base.AppTest.write

    def setUp(self):
        base.AppTest.setUp(self)
        self.zip = os.path.join(self.root, "Flipper-IRDB-main.zip")
        with zipfile.ZipFile(self.zip, "w") as archive:
            for name, text in COLLECTION.items():
                archive.writestr("Flipper-IRDB-main/" + name, text)
        self.app.devices = [{"deviceid": 1, "name": "电视"}]
        self.db = self.app._irdb()

    def hear(self, protocol, address, command, toggle=0):
        self.app.flip["heard_at"] = 0
        wave = flipper_ir.encode(protocol, address, command, toggle)[1]
        self.app._flip_done("flip_listen", {"timings": received(wave, random.Random(1))}, None)

    def open(self):
        self.db.install(self.zip)
        self.press("6", "6")                # home -> Key-ID match -> first entry
        self.assertEqual((self.app.screen, self.app.flip["stage"]), ("flipper", "listen"))

    def paths(self):
        return [(r["label"], r["hits"]) for r in self.app.flip["results"]]

    def test_index_and_search(self):
        steps = []
        self.assertFalse(self.db.ready())
        self.db.install(self.zip, lambda step, value: steps.append(step))
        self.assertTrue(self.db.ready())
        self.assertIn("fetch", steps)
        self.assertEqual(self.db.info(), (5, 13))
        code = flipper_db.signature(flipper_ir.encode("NEC", 4, 8)[1])
        self.assertEqual([r["path"] for r in self.db.search([code])], ["Flipper-IRDB-main/TVs/LG/LG_C1.ir"])
        # same bits, other header: not the same signal
        self.assertEqual(self.db.search([(code[0], 2000, 2000)]), [])

    def test_failed_or_cancelled_install_keeps_the_old_database(self):
        self.db.install(self.zip)
        bad = self.write("bad.zip", "no zip")
        with self.assertRaises(zipfile.BadZipFile):
            self.db.install(bad)
        stop = threading.Event()
        stop.set()
        with self.assertRaises(flipper_db.Cancelled):
            self.db.install(self.zip, stop=stop)
        self.assertTrue(self.db.ready())
        self.assertEqual(len(os.listdir(self.db.folder)), 2)

    def test_labels(self):
        for path, want in (("TVs/LG/LG_C1.ir", "LG C1"), ("Fans/Dyson/AM07.ir", "Dyson AM07"),
                           ("_Converted_/CSV/Y/Yamaha/DVD_Receiver/120_-1.ir", "Yamaha DVD Receiver"),
                           ("_Converted_/IR_Plus/H/HITEKER/TV-1.ir", "HITEKER TV-1"),
                           ("LED_Lighting/Unknown/DMX_Light.ir", "DMX Light")):
            self.assertEqual(flipper_db.label("Flipper-IRDB-main/" + path), want)

    def test_keys_narrow_the_list_and_import(self):
        self.open()
        self.hear("Samsung32", 7, 2)
        # B and its converted twin are one entry; the fuller remote comes first
        self.assertEqual(self.paths(), [("Samsung A", 1), ("Samsung B", 1)])
        self.assertEqual(self.app.flip["left"], 2)
        self.hear("Samsung32", 7, 2)                        # same key again changes nothing
        self.assertEqual(len(self.app.flip["codes"]), 1)
        self.hear("Samsung32", 7, 99)                       # unknown key neither
        self.assertEqual(len(self.app.flip["codes"]), 1)
        self.hear("Samsung32", 7, 243)
        self.assertEqual(self.paths(), [("Samsung A", 2), ("Samsung B", 1)])
        self.assertEqual(self.app.flip["left"], 1)
        self.app.draw()
        self.press("6")
        self.assertEqual(self.app.screen, "mylearned")
        self.assertEqual(self.app.items[self.app.sel]["data"], "自学·Samsung A")
        self.assertEqual(irlearn.remote_meta("自学·Samsung A")["type"], "电视")
        self.press("ENTER", "4")
        self.assertEqual(len(self.sent), 1)

    def test_toggle_bit_does_not_matter(self):
        self.open()
        self.hear("RC5", 5, 12, toggle=1)
        self.assertEqual(self.paths(), [("Dyson AM07", 1)])

    def test_reset_pause_and_back(self):
        self.open()
        self.hear("NEC", 4, 8)
        self.press("8")
        self.assertEqual(self.paths(), [])
        self.app.flip["active_at"] = 0
        self.app._flip_done("flip_listen", {}, None)
        self.assertEqual(self.app.flip["stage"], "paused")
        self.press("4")
        self.assertEqual(self.app.flip["stage"], "listen")
        self.app._flip_done("flip_listen", None, "no /dev/lirc1")
        self.assertEqual(self.app.flip["err"], "no /dev/lirc1")
        self.press("7")
        self.assertEqual((self.app.screen, self.app.flow), ("types", "automatch"))

    def test_setup_uses_a_copied_archive(self):
        self.press("6", "6")
        self.assertEqual((self.app.flip["stage"], self.app.flip["source"]), ("setup", self.zip))
        self.press("6")
        self.assertEqual(self.app.flip["stage"], "install")
        self.app._flip_done("flip_install", None, "disk full")
        self.assertIn("disk full", self.app.flip["err"])
        self.db.install(self.zip)
        self.app._flip_done("flip_install", None, None)
        self.assertEqual(self.app.flip["stage"], "listen")
        self.press("R")
        self.assertEqual(self.app.flip["stage"], "setup")
        self.press("7")
        self.assertEqual(self.app.flip["stage"], "listen")

    def test_recorded_power_key_is_taken_over(self):
        self.db.install(self.zip)
        self.app.device = self.app.devices[0]
        self.app.match = {"timings": flipper_ir.encode("NEC", 4, 8)[1], "mode": "category"}
        self.app.match_next_sel = 0
        self.app.go("match_next")
        self.press("5", "5", "5", "6")
        self.assertEqual(self.paths(), [("LG C1", 1)])
        self.press("7")
        self.assertEqual(self.app.screen, "match_next")

    def test_brand_compare_without_match_reports_it(self):
        # regression: a local variable hid the translation function here
        jobs = []
        self.app.device = self.app.devices[0]
        self.app.match = {"timings": [9000, 4500] + [560] * 65, "desc": ""}
        with mock.patch.object(base.remote.Job, "start", lambda _s, kind, label, fn, **k: jobs.append(fn)), \
                mock.patch.object(base.remote.miir, "brand_tree", lambda *a: {"groups": []}):
            self.app._match_compare_brand({"brandid": 1, "name": "小米"})
            self.assertIn("小米", jobs[0]()["err"])


if __name__ == "__main__":
    unittest.main()
