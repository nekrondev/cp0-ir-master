# -*- coding: utf-8 -*-
"""Flipper Zero .ir import: protocols, file format, file browser and playback."""
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

os.environ.setdefault("CP0_IR_LANG", "zh")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
import flipper_ir
import irlearn

try:
    import cp0_ir_remote as remote
    HAVE_APP = hasattr(remote.ImageDraw, "Draw")
except (ImportError, AttributeError):
    HAVE_APP = False

SAMPLE = """Filetype: IR signals file
Version: 1
#
name: Power
type: parsed
protocol: NECext
address: EE 87 00 00
command: 5D A0 00 00
#
name: Vol_up
type: parsed
protocol: RC5
address: 05 00 00 00
command: 10 00 00 00
#
name: Ch_next
type: parsed
protocol: SIRC
address: 01 00 00 00
command: 10 00 00 00
#
name: Vol_dn
type: raw
frequency: 36000
duty_cycle: 0.330000
data: 504 3432 502 483 500 484 510 502 502 482 501 485
#
name: Play_pause
type: parsed
protocol: Samsung32
address: 07 00 00 00
command: 02 00 00 00
#
name: Power
type: parsed
protocol: NEC
address: 04 00 00 00
command: 08 00 00 00
#
name: Broken
type: parsed
protocol: FutureProtocol
address: 01 00 00 00
command: 02 00 00 00
#
name: Short
type: raw
frequency: 38000
data: 500 500 500
"""


def bits_lsb(values):
    return sum(bit << i for i, bit in enumerate(values))


def distance_bits(wave, threshold):
    return [int(space > threshold) for space in wave[3::2]]


def half_bits(wave, unit):
    """Expand an alternating waveform to one level per unit."""
    out = []
    for i, us in enumerate(wave):
        out += [1 - i % 2] * round(us / unit)
    return out


class ProtocolTest(unittest.TestCase):
    def wave(self, *args):
        return flipper_ir.encode(*args)

    def test_nec_matches_the_apps_own_decoder(self):
        freq, wave = self.wave("NEC", 0x04, 0x08)
        self.assertEqual((freq, len(wave), wave[:2]), (38000, 67, [9000, 4500]))
        self.assertEqual(irlearn.nec_decode(wave), (0x04, 0x08, False))
        # LG power, widely published as 0x20DF10EF (first bit sent = leftmost)
        text = "".join(map(str, distance_bits(wave, 1000)))
        self.assertEqual(int(text, 2), 0x20DF10EF)

    def test_necext_sends_both_16_bit_words_unchanged(self):
        bits = distance_bits(self.wave("NECext", 0x87EE, 0xA05D)[1], 1000)
        self.assertEqual((bits_lsb(bits[:16]), bits_lsb(bits[16:])), (0x87EE, 0xA05D))

    def test_nec42(self):
        bits = distance_bits(self.wave("NEC42", 0x1234 & 0x1FFF, 0xA5)[1], 1000)
        self.assertEqual(len(bits), 42)
        self.assertEqual((bits_lsb(bits[:13]), bits_lsb(bits[13:26])), (0x1234, 0x1234 ^ 0x1FFF))
        self.assertEqual((bits_lsb(bits[26:34]), bits_lsb(bits[34:])), (0xA5, 0x5A))
        bits = distance_bits(self.wave("NEC42ext", 0x2ABCDEF, 0xBEEF)[1], 1000)
        self.assertEqual((bits_lsb(bits[:26]), bits_lsb(bits[26:])), (0x2ABCDEF, 0xBEEF))

    def test_samsung_power(self):
        wave = self.wave("Samsung32", 0x07, 0x02)[1]
        self.assertEqual(wave[:2], [4500, 4500])
        # Samsung TV power, widely published as 0xE0E040BF
        text = "".join(map(str, distance_bits(wave, 1000)))
        self.assertEqual(int(text, 2), 0xE0E040BF)

    def test_sirc_against_a_recorded_remote(self):
        # address 0x10, command 0x15 as received from a real Sony remote
        recorded = [2420, 608, 1194, 608, 596, 604, 1198, 603, 591, 610, 1192, 609, 596, 605, 599, 601,
                    593, 607, 597, 604, 590, 610, 594, 606, 1196]
        freq, wave = self.wave("SIRC", 0x10, 0x15)
        self.assertEqual((freq, len(wave)), (40000, 25 * 3 + 2))
        for got, want in zip(wave[:25], recorded):
            self.assertLess(abs(got - want), 30)
        self.assertEqual(wave[:25], wave[26:51])
        self.assertEqual(sum(wave[:26]), 45000)
        for name, size in (("SIRC15", 15), ("SIRC20", 20)):
            wave = self.wave(name, 0x97, 0x15)[1]
            bits = [int(us > 900) for us in wave[2:2 + 2 * size:2]]
            self.assertEqual((bits_lsb(bits[:7]), bits_lsb(bits[7:])), (0x15, 0x97))

    def test_rc5_manchester(self):
        for name, field in (("RC5", 1), ("RC5X", 0)):
            for toggle in (0, 1):
                freq, wave = self.wave(name, 0x05, 0x35, toggle)
                half = [0] + half_bits(wave, 888)
                half += [0] * (28 - len(half))
                pairs = list(zip(half[::2], half[1::2]))
                self.assertEqual(freq, 36000)
                self.assertTrue(all(a != b for a, b in pairs))
                text = "".join(str(b) for _a, b in pairs)
                self.assertEqual(text, "1%d%d%s%s" % (field, toggle, format(5, "05b"), format(0x35, "06b")))

    def test_rc6_manchester(self):
        for toggle in (0, 1):
            freq, wave = self.wave("RC6", 0x27, 0x0C, toggle)
            self.assertEqual((freq, wave[0]), (36000, 2666))
            half = half_bits(wave, 444)[8:]
            half += [0] * (44 - len(half))
            self.assertEqual(half[8:12], [toggle] * 2 + [1 - toggle] * 2)
            half = half[:8] + half[12:]
            self.assertEqual("".join(str(a) for a in half[::2]),
                             "1000" + format(0x27, "08b") + format(0x0C, "08b"))

    def test_kaseikyo_rca_pioneer(self):
        # Panasonic TV power: bytes 02 20 80 00 3D BD... (vendor 0x2002, command 0x3D0)
        bits = distance_bits(self.wave("Kaseikyo", 0x00200280, 0x3D0)[1], 800)
        data = [bits_lsb(bits[i:i + 8]) for i in range(0, 48, 8)]
        self.assertEqual(data, [0x02, 0x20, 0x80, 0x00, 0x3D, 0xBD])
        bits = distance_bits(self.wave("RCA", 0xF, 0x2A)[1], 1500)
        self.assertEqual([bits_lsb(bits[a:b]) for a, b in ((0, 4), (4, 12), (12, 16), (16, 24))],
                         [0xF, 0x2A, 0x0, 0xD5])
        freq, wave = self.wave("Pioneer", 0xA5, 0x1C)
        self.assertEqual((freq, len(wave)), (40000, 67 * 2 + 1))
        self.assertEqual(wave[:67], wave[68:])

    def test_every_protocol_fits_the_driver(self):
        for name in flipper_ir.PROTOCOLS:
            _freq, wave = self.wave(name, 0xFFFFFFFF, 0xFFFFFFFF, 1)
            self.assertEqual(len(wave) % 2, 1, name)
            self.assertEqual(flipper_ir._fit(wave), wave, name)
            self.assertTrue(all(us > 0 for us in wave), name)


class FileTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name

    def write(self, name, text=SAMPLE, **kw):
        path = os.path.join(self.root, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", **kw) as fh:
            fh.write(text)
        return path

    def test_load(self):
        for newline in ("\n", "\r\n"):
            data = flipper_ir.load(self.write("TVs/Samsung_BN59.ir", newline=newline))
            self.assertEqual((data["title"], data["type"], data["skipped"]), ("Samsung BN59", "电视", 2))
            self.assertEqual([(k[0], k[1], bool(k[3])) for k in data["keys"]], [
                ("power", 38000, False), ("vol+", 36000, True), ("ch+", 40000, False),
                ("vol-", 36000, False), ("播放/暂停", 38000, False), ("power 2", 38000, False)])
            self.assertEqual(data["keys"][3][2][:3], [504, 3432, 502])

    def test_rejects_other_files(self):
        for text in ("", "hello", "Filetype: Flipper SubGhz RAW File\nVersion: 1\n",
                     "Filetype: IR signals file\nVersion: 1\n"):
            with self.assertRaises(ValueError):
                flipper_ir.load(self.write("x.ir", text))
        with mock.patch.object(flipper_ir, "MAX_BYTES", 10), self.assertRaises(ValueError):
            flipper_ir.load(self.write("big.ir"))

    def test_key_limit(self):
        with mock.patch.object(flipper_ir, "MAX_KEYS", 2):
            data = flipper_ir.load(self.write("a.ir"))
        self.assertEqual((len(data["keys"]), data["skipped"]), (2, 6))

    def test_long_recording_is_cut_at_a_frame_gap(self):
        frame = [500] * 101
        wave = (frame + [40000]) * 12 + frame
        cut = flipper_ir._fit(wave)
        self.assertLessEqual(len(cut), flipper_ir.MAX_PULSES)
        self.assertLessEqual(sum(cut), flipper_ir.MAX_TOTAL_US)
        self.assertEqual(cut[-101:], frame)
        self.assertEqual(flipper_ir._fit([500] * 3001), [])

    def test_category(self):
        for path, want in (("/x/ACs/LG/a.ir", "空调"), ("/x/Fans/b.ir", "风扇"), ("/x/LED_Lighting/c.ir", "灯泡"),
                           ("/x/SoundBars/Sony/d.ir", "功放"), ("/x/Projectors/e.ir", "投影仪"),
                           ("/home/pi/Dyson_fan.ir", "风扇"), ("/home/pi/thing.ir", "自定义")):
            self.assertEqual(flipper_ir.guess_category(path, []), want, path)
        self.assertEqual(flipper_ir.guess_category("/home/pi/thing.ir", ["vol+", "input"]), "电视")

    def test_list_folder(self):
        for name in ("b.IR", "A.ir", "note.txt", ".hidden.ir", "sub/x.ir", ".git/x.ir"):
            self.write(name)
        folders, files = flipper_ir.list_folder(self.root)
        self.assertEqual((folders, [f for f, _ in files]), (["sub"], ["A.ir", "b.IR"]))


@unittest.skipUnless(HAVE_APP, "needs Pillow and numpy")
class AppTest(FileTest):
    def setUp(self):
        FileTest.setUp(self)
        data = os.path.join(self.root, ".data")
        env = {"HOME": self.root, "XDG_CONFIG_HOME": data}
        for patcher in (mock.patch.dict(os.environ, env),
                        mock.patch.object(irlearn, "DATA_DIR", data),
                        mock.patch.object(irlearn, "DB_PATH", os.path.join(data, "learned.json")),
                        mock.patch.object(irlearn, "LOG_PATH", os.path.join(data, "learn.log")),
                        mock.patch.object(flipper_ir, "volumes", lambda: []),
                        mock.patch.object(remote.Job, "start", lambda *a, **k: None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sent = []
        play = mock.patch.object(irlearn, "play", lambda freq, timings: self.sent.append((freq, list(timings))))
        play.start()
        self.addCleanup(play.stop)
        self.app = remote.App(fb=None, kb=None)

    def press(self, *names):
        codes = {v: k for k, v in remote.KEYS.items()}
        for name in names:
            self.app.on_key(codes[name], 1)
            self.app.on_key(codes[name], 0)
            for thread in threading.enumerate():
                if thread is not threading.current_thread() and thread.daemon:
                    thread.join(2)

    def labels(self):
        return [it["label"] for it in self.app.items]

    def import_sample(self):
        self.write("Remotes/TVs/Samsung.ir")
        self.press("7", "8")                        # home -> Learn -> Import
        self.assertEqual(self.app.screen, "import")
        self.assertEqual(self.labels(), ["..", "Remotes"])
        self.press("5", "6", "5", "6", "5")
        self.assertEqual(self.labels(), ["..", "Samsung.ir"])
        self.press("6")

    def test_browse_import_and_send(self):
        self.import_sample()
        self.assertEqual(self.app.screen, "mylearned")
        self.assertEqual(self.app.items[self.app.sel]["data"], "自学·Samsung")
        self.assertIn("Samsung", self.app.toast[0])
        self.press("ENTER")
        self.assertEqual(self.app.screen, "remote")
        self.press("4", "6", "6", "5")
        freqs = [freq for freq, _ in self.sent]
        self.assertEqual(freqs, [38000, 36000, 36000, 36000])
        self.assertEqual(irlearn.nec_decode(self.sent[0][1]), None)     # NECext without inverse
        self.assertNotEqual(self.sent[1][1], self.sent[2][1])           # RC5 toggle bit
        self.app.draw()

    def test_every_imported_key_can_be_reached(self):
        self.import_sample()
        self.press("ENTER")
        reachable = set(self.app.ir_keys) | {key for _l, key in self.app.footer_slots}
        have = {k for k, _ in irlearn.remote_keys("自学·Samsung")}
        self.assertEqual(have - reachable, set())
        self.app.grid_sel = self.app.ir_keys.index("ch+")
        self.press("ENTER")
        self.assertEqual(self.sent[-1][0], 40000)

    def test_second_import_remembers_folder_and_keeps_first(self):
        self.import_sample()
        self.press("ESC", "7", "8")
        self.assertEqual(self.labels(), ["..", "Samsung.ir"])
        self.press("5", "6")
        self.assertEqual([r[0] for r in irlearn.list_learned()], ["自学·Samsung", "自学·Samsung #2"])

    def test_back_returns_through_history(self):
        self.write("a/b/x.ir")
        self.press("7", "8", "5", "6", "5", "6")
        self.assertIn("x.ir", self.labels())
        self.press("7")
        self.assertEqual(self.labels(), ["..", "b"])
        self.assertEqual(self.app.sel, 1)
        self.press("ESC", "ESC")
        self.assertEqual(self.app.screen, "learntypes")

    def test_bad_file_and_vanished_folder(self):
        self.write("bad.ir", "nothing")
        os.mkdir(os.path.join(self.root, "gone"))
        self.press("7", "8")
        os.rmdir(os.path.join(self.root, "gone"))
        self.press("5", "6")
        self.assertEqual(self.app.screen, "import")
        self.press("5", "6")
        self.assertEqual(self.app.screen, "import")
        self.assertIn("导入失败", self.app.toast[0])
        self.assertEqual(irlearn.list_learned(), [])
        self.press("7")
        self.assertEqual(self.app.screen, "learntypes")

    def test_new_recording_replaces_imported_signal(self):
        self.import_sample()
        irlearn.store_key("vol+", [9000, 4500] + [560] * 21, 38000, "自学·Samsung")
        meta = irlearn.remote_meta("自学·Samsung")
        self.assertNotIn("vol+", meta["freqs"])
        self.assertNotIn("vol+", meta["alt"])
        # resume learning must not ask again for keys stored under library names
        self.app._resume_learn("自学·Samsung")
        self.assertNotIn(self.app.learn["key"], ("电源", "音量+", "音量-"))


if __name__ == "__main__":
    unittest.main()
