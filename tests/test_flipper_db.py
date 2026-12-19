# -*- coding: utf-8 -*-
"""Key-ID match against the offline Flipper collection."""
import os
import random
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_flipper_ir as base
import flipper_db
import i18n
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


def raw_key(name, wave, frequency="38000"):
    return "#\nname: %s\ntype: raw\nfrequency: %s\nduty_cycle: 0.33\ndata: %s\n" % (
        name, frequency, " ".join(map(str, wave)))


NEC_POWER = flipper_ir.encode("NEC", 0x12, 0x30)[1]


class LibraryTest(unittest.TestCase):
    """The live database survives failed, empty and cancelled updates."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.db = flipper_db.Database(os.path.join(self.root, "irdb"))
        self.first = self.archive("first.zip", COLLECTION)
        self.db.install(self.first)
        self.version = self.db.version()
        self.lg = flipper_db.signature(flipper_ir.encode("NEC", 4, 8)[1])

    def archive(self, name, files):
        path = os.path.join(self.root, name)
        with zipfile.ZipFile(path, "w") as archive:
            for member, text in files.items():
                archive.writestr("Flipper-IRDB-main/" + member, text)
        return path

    def assert_old_pair_works(self):
        self.assertEqual(self.db.version(), self.version)
        self.assertTrue(self.db.ready())
        found = self.db.search([self.lg])
        self.assertEqual([r["path"] for r in found], ["Flipper-IRDB-main/TVs/LG/LG_C1.ir"])
        self.assertEqual(self.db.load(found[0]["path"], found[0]["version"])["title"], "LG C1")
        self.assertEqual(sorted(os.listdir(self.db.folder)), sorted(["current", self.version]))

    def test_empty_archives_are_rejected(self):
        broken = ir_file() + raw_key("Bad", [0, 0, 0])
        for files in ({"README.md": "x"}, {"TVs/X/Broken.ir": broken}, {"TVs/X/NoHeader.ir": "name: a\n"}):
            with self.assertRaises(ValueError):
                self.db.install(self.archive("empty.zip", files))
            self.assert_old_pair_works()

    def test_cancel_during_indexing_wins_over_a_slow_build(self):
        # the app only waits 350 ms for a cancelled job; the build may finish much later
        entered, release, outcome = threading.Event(), threading.Event(), []
        build = flipper_db.Database._build

        def slow_build(*args):
            entered.set()
            release.wait(5)
            return build(*args)

        stop = threading.Event()

        def run():
            try:
                self.db.install(self.archive("second.zip", COLLECTION), stop=stop)
                outcome.append("published")
            except flipper_db.Cancelled:
                outcome.append("cancelled")

        with mock.patch.object(flipper_db.Database, "_build", staticmethod(slow_build)):
            worker = threading.Thread(target=run)
            worker.start()
            self.assertTrue(entered.wait(5))
            flipper_db.cancel(stop)
            release.set()
            worker.join(5)
        self.assertEqual(outcome, ["cancelled"])
        self.assert_old_pair_works()

    def test_cancel_waits_for_a_publish_in_progress(self):
        stop, order = threading.Event(), []
        replace = os.replace

        def slow_replace(src, dst):
            order.append("publish")
            threading.Thread(target=lambda: (flipper_db.cancel(stop), order.append("cancel"))).start()
            time.sleep(0.2)                     # cancel() must block until the switch is done
            replace(src, dst)

        with mock.patch.object(flipper_db.os, "replace", slow_replace):
            self.db.install(self.archive("second.zip", COLLECTION), stop=stop)
        for _ in range(50):
            if "cancel" in order:
                break
            time.sleep(0.02)
        self.assertEqual(order, ["publish", "cancel"])
        self.assertNotEqual(self.db.version(), self.version)
        self.assertEqual(len(os.listdir(self.db.folder)), 2)

    def test_failed_switch_keeps_the_old_pair(self):
        with mock.patch.object(flipper_db.os, "replace", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                self.db.install(self.archive("second.zip", COLLECTION))
        self.assert_old_pair_works()

    def test_failed_download_and_bad_zip_keep_the_old_pair(self):
        bad = os.path.join(self.root, "bad.zip")
        with open(bad, "w") as fh:
            fh.write("no zip")
        with self.assertRaises(zipfile.BadZipFile):
            self.db.install(bad)
        self.assert_old_pair_works()
        with mock.patch.object(flipper_db.urllib.request, "urlopen", side_effect=OSError("offline")):
            with self.assertRaises(OSError):
                self.db.install(None)
        self.assert_old_pair_works()

    def test_result_of_a_replaced_version_is_not_imported(self):
        old = self.db.search([self.lg])[0]
        self.db.install(self.archive("second.zip", {"TVs/LG/LG_C1.ir": ir_file(("Power", "RC5", 1, 1))}))
        with self.assertRaises(ValueError):
            self.db.load(old["path"], old["version"])

    def test_headers_accepted_alike_by_index_and_import(self):
        teac = "Filetype: Bruce IR File\nVersion: 1\n#\n# Teac RC-1313\n" + raw_key("Power", NEC_POWER)
        other = "Filetype: Flipper SubGhz Key File\nVersion: 1\n" + raw_key("Power", NEC_POWER)
        self.db.install(self.archive("second.zip", {
            "Audio_and_Video_Receivers/TEAC/RC-1313.ir": teac, "Other/SubGhz.ir": other}))
        found = self.db.search([flipper_db.signature(NEC_POWER)])
        self.assertEqual([r["path"][-10:] for r in found], ["RC-1313.ir"])
        self.assertEqual([k[0] for k in self.db.load(found[0]["path"], found[0]["version"])["keys"]], ["power"])
        with self.assertRaises(ValueError):
            flipper_ir.parse(other, "SubGhz.ir")

    def test_key_limit_keeps_the_matched_key_and_shows_the_import_count(self):
        keys = [("K%d" % c, "NEC", 0x20, c) for c in range(161)]
        text = ir_file(*keys) + raw_key("Broken", [1, 2]) + raw_key("Huge", NEC_POWER, "1e400")
        self.db.install(self.archive("second.zip", {"LED_Lighting/PixMob/PixMob_special.ir": text}))
        heard = [flipper_db.signature(flipper_ir.encode("NEC", 0x20, 150)[1])]
        found = self.db.search(heard)
        self.assertEqual(found[0]["keys"], flipper_ir.MAX_KEYS)
        data = self.db.load(found[0]["path"], found[0]["version"], heard)
        names = [k[0] for k in data["keys"]]
        self.assertEqual(len(names), flipper_ir.MAX_KEYS)
        self.assertIn("K150", names)
        self.assertEqual(names[:3], ["K0", "K1", "K2"])            # file order kept
        self.assertEqual(data["skipped"], 161 + 2 - flipper_ir.MAX_KEYS)

    def test_non_finite_frequencies_are_skipped_in_both_paths(self):
        text = ir_file() + "".join(raw_key("F%d" % i, NEC_POWER, f) for i, f in
                                   enumerate(("1e400", "-1e400", "nan", "inf", "38e3x")))
        text += raw_key("Good", flipper_ir.encode("NEC", 9, 9)[1])
        self.db.install(self.archive("second.zip", {"TVs/X/Odd.ir": text}))
        self.assertEqual(self.db.search([flipper_db.signature(NEC_POWER)]), [])
        found = self.db.search([flipper_db.signature(flipper_ir.encode("NEC", 9, 9)[1])])
        self.assertEqual(found[0]["keys"], 1)
        data = self.db.load(found[0]["path"], found[0]["version"])
        self.assertEqual(([k[0] for k in data["keys"]], data["skipped"]), (["Good"], 5))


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

    def test_update_with_r_refreshes_the_results(self):
        self.open()
        self.hear("Samsung32", 7, 2)
        stale = list(self.app.flip["results"])
        self.assertEqual(stale[0]["label"], "Samsung A")
        # the update gives the same path another remote
        changed = dict(COLLECTION)
        changed["TVs/Samsung/Samsung_A.ir"] = ir_file(("Power", "NEC", 4, 9))
        newer = os.path.join(self.root, "newer.zip")
        with zipfile.ZipFile(newer, "w") as archive:
            for name, text in changed.items():
                archive.writestr("Flipper-IRDB-main/" + name, text)
        self.press("R")
        self.app.flip["source"] = newer
        self.press("6")
        self.db.install(newer)                      # what the background job does
        self.app._flip_done("flip_install", None, None)
        self.assertEqual(self.paths(), [("Samsung B", 1)])
        # a result kept from before the update is refused instead of importing the wrong remote
        self.app.flip["results"], self.app.flip["sel"] = stale, 0
        self.press("6")
        self.assertEqual(self.app.screen, "flipper")
        self.assertEqual(irlearn.remote_meta("自学·Samsung A"), {})
        self.assertEqual(self.paths(), [("Samsung B", 1)])

    def test_escape_during_install_cancels_it(self):
        self.press("6", "6")
        self.press("6")
        stop = self.app.flip["stop"]
        with mock.patch.object(flipper_db, "cancel", wraps=flipper_db.cancel) as cancel:
            self.press("ESC")
        cancel.assert_called_once_with(stop)
        self.assertTrue(stop.is_set())
        self.assertEqual(self.app.flip["stage"], "setup")
        self.assertNotIn("stop", self.app.flip)

    def test_brand_compare_without_match_reports_it(self):
        # regression: a local variable hid the translation function here
        jobs = []
        self.app.device = self.app.devices[0]
        self.app.match = {"timings": [9000, 4500] + [560] * 65, "desc": ""}
        with mock.patch.object(base.remote.Job, "start", lambda _s, kind, label, fn, **k: jobs.append(fn)), \
                mock.patch.object(base.remote.miir, "brand_tree", lambda *a: {"groups": []}):
            self.app._match_compare_brand({"brandid": 1, "name": "小米"})
            self.assertIn("小米", jobs[0]()["err"])


@unittest.skipUnless(base.HAVE_APP, "needs Pillow and numpy")
class RemoteViewTest(unittest.TestCase):
    press = base.AppTest.press

    def setUp(self):
        base.AppTest.setUp(self)

    def test_shortcut_letter_only_on_the_key_it_sends(self):
        # Panasonic_N2QAYB001009.ir has both Exit and Back
        names = ("Power", "Exit", "Up", "Ok", "Down", "Left", "Right", "Back", "Vol_up", "Mute")
        keys = [(flipper_ir.key_name(n), 38000, flipper_ir.encode("NEC", 1, i)[1], None)
                for i, n in enumerate(names)]
        name = irlearn.import_remote("Panasonic N2QAYB001009", "电视", keys)
        self.app.open_learned(name)
        letters = {}
        for slot, key in enumerate(self.app.ir_keys):
            if key is not None:
                label = self.app._remote_cell_label(key, slot % len(base.remote.GRID_SLOT_KEYS))
                letters[key] = label.rsplit(" · ", 1)[1] if " · " in label else ""
        self.assertEqual(letters["back"], "N")
        self.assertEqual(letters["Exit"], "")
        self.assertEqual(letters["up"], "U")
        self.press("N")
        self.assertEqual(self.sent[-1][1], flipper_ir.encode("NEC", 1, names.index("Back"))[1])

    def test_selected_category_tab_stays_visible(self):
        types = ("电视", "空调", "风扇", "灯泡", "空气净化器", "热水器", "电饭煲", "投影仪", "单反")
        for t in types:
            irlearn.import_remote("R " + t, t, [("power", 38000, NEC_POWER, None)])
        for lang in ("en", "zh"):
            i18n.set_language(lang)
            self.addCleanup(i18n.set_language, "zh")
            self.app.open_my_learned()
            self.assertEqual(len(self.app.my_tabs), len(types) + 1)
            for cur in range(len(self.app.my_tabs)):
                self.app.my_tab = cur
                shown, _left, _right = self.app._my_tab_layout()
                self.assertIn(cur, [i for i, _x, _w in shown], (lang, cur))
                for _i, x, w in shown:
                    self.assertGreaterEqual(x, 6)
                    self.assertLessEqual(x + w, base.remote.W - 6)
                self.app.draw()
            self.press("RIGHT")                     # wraps around to "All"
            self.assertEqual(self.app.my_tab, 0)


if __name__ == "__main__":
    unittest.main()
