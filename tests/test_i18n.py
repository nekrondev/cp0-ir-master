# -*- coding: utf-8 -*-
"""Language detection, catalog completeness and an English pass over every screen."""
import ast
import json
import os
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("CP0_IR_LANG", "zh")
SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src")
sys.path.insert(0, SRC)
import i18n
from i18n_en import CHIPS, MESSAGES, NAMES

HAN = re.compile("[㐀-鿿]")
FIELD = re.compile(r"%(?:\.\d+)?[a-zA-Z%]")


def lang(value):
    return mock.patch.object(i18n, "LANG", value)


class DetectTest(unittest.TestCase):
    def check(self, want, env, *files):
        paths = []
        with tempfile.TemporaryDirectory() as folder:
            for n, body in enumerate(files):
                paths.append(os.path.join(folder, str(n)))
                with open(paths[-1], "w") as fh:
                    fh.write(body)
            self.assertEqual(i18n.detect(env, paths), want, (env, files))

    def test_environment(self):
        for value in ("zh_CN.UTF-8", "zh_CN", "zh_SG.utf8", "zh_TW.UTF-8", "zh", "cmn_TW.UTF-8"):
            self.check("zh", {"LANG": value})
        for value in ("en_US.UTF-8", "de_DE.UTF-8", "C.UTF-8", "C", "POSIX", "ja_JP.UTF-8"):
            self.check("en", {"LANG": value})

    def test_precedence(self):
        self.check("en", {"LANG": "zh_CN.UTF-8", "LC_ALL": "en_US.UTF-8"})
        self.check("zh", {"LANG": "en_US.UTF-8", "LC_MESSAGES": "zh_CN.UTF-8"})
        self.check("zh", {"LANG": "en_US.UTF-8", "LC_ALL": "", "LANGUAGE": "zh_CN:en"})
        self.check("en", {"LANG": "C.UTF-8", "LANGUAGE": "zh_CN"})
        self.check("en", {"LANG": "zh_CN.UTF-8", "CP0_IR_LANG": "en"})

    def test_system_files_are_used_without_environment(self):
        self.check("zh", {}, '# comment\nLANG="zh_CN.UTF-8"\n')
        self.check("zh", {}, "", "LANG=zh_CN.UTF-8\n")
        self.check("en", {"LANG": "en_GB.UTF-8"}, "LANG=zh_CN.UTF-8\n")
        self.check("en", {})
        self.assertEqual(i18n.detect({}, ["/nonexistent/locale"]), "en")


class CatalogTest(unittest.TestCase):
    def test_every_source_string_has_english(self):
        missing = []
        for name in ("cp0_ir_remote.py", "flipper_db.py", "flipper_ir.py", "irlearn.py", "kkac.py", "miir.py"):
            with open(os.path.join(SRC, name), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            docs = {id(n.body[0].value) for n in ast.walk(tree)
                    if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))
                    and n.body and isinstance(n.body[0], ast.Expr)}
            for n in ast.walk(tree):
                if (isinstance(n, ast.Constant) and isinstance(n.value, str)
                        and id(n) not in docs and HAN.search(n.value)):
                    with lang("en"):
                        # Stored identifiers such as "键%d" are translated once filled in.
                        shown = i18n.tr(n.value.replace("%d", "7").replace("%s", "7"))
                        if HAN.search(i18n.tr(n.value)) and HAN.search(shown):
                            missing.append((name, n.lineno, n.value))
        # font probe, and the stored name prefix (always followed by a name)
        missing = [m for m in missing if m[2] != "小"]
        self.assertEqual(missing, [])

    def test_placeholders_match(self):
        for source, english in MESSAGES.items():
            self.assertEqual(FIELD.findall(source), FIELD.findall(english), source)
        for table in (MESSAGES, NAMES, CHIPS):
            for english in table.values():
                self.assertIsNone(HAN.search(english), english)

    def test_stored_labels(self):
        with lang("en"):
            for source, english in (
                ("自学·电视 #1", "Learned·TV #1"), ("客厅·小米 电视", "Living room·Xiaomi TV"),
                ("创维 方案 2", "Skyworth Set 2"), ("#231 · 12键", "#231 · 12 keys"),
                ("键12", "Key 12"), ("自定义 1", "Custom 1"), ("TV", "TV"),
                ("上海某某", "上海某某"),       # unknown words stay whole
            ):
                self.assertEqual(i18n.tr(source), english)
                self.assertEqual(i18n.tr(english), english)
        with lang("zh"):
            self.assertEqual(i18n.tr("自学·电视 #1"), "自学·电视 #1")


try:
    from PIL import ImageDraw, ImageFont
    import cp0_ir_remote as remote
    import irlearn
    import kkac
    HAVE_FONT = any(os.path.exists(p) for p, _ in remote.FONT_REG[:1])
    HAVE_APP = True
    KEYS_BY_NAME = {v: k for k, v in remote.KEYS.items()}
except (ImportError, AttributeError):
    HAVE_FONT = HAVE_APP = False


class LanguageSettingTest(unittest.TestCase):
    """Saved Auto / 中文 / English choice."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(i18n.set_language, i18n.LANG)
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": folder.name, "CP0_IR_LANG": "de_DE.UTF-8"})
        env.start()
        self.addCleanup(env.stop)

    def test_apply(self):
        self.assertEqual(i18n.apply("zh"), "zh")
        self.assertEqual(i18n.apply("en"), "en")
        with mock.patch.dict(os.environ, {"CP0_IR_LANG": "zh_CN.UTF-8"}):
            self.assertEqual(i18n.apply("auto"), "zh")
            self.assertEqual(i18n.choice_label("auto"), "自动（中文）")
            self.assertEqual(i18n.apply("something else"), "zh")
            self.assertEqual(i18n.apply(None), "zh")
        self.assertEqual(i18n.apply("auto"), "en")
        self.assertEqual(i18n.choice_label("auto"), "Auto (English)")
        self.assertEqual((i18n.choice_label("zh"), i18n.choice_label("en")), ("中文", "English"))

    @unittest.skipUnless(HAVE_APP, "needs Pillow and numpy")
    def test_l_on_home_cycles_saves_and_restores(self):
        i18n.set_language("en")                      # system: English (see CP0_IR_LANG above)
        app = remote.App(fb=None, kb=None)
        self.assertEqual(app.screen, "home")
        seen = []
        for _ in range(4):
            app.on_key(KEYS_BY_NAME["L"], 1)
            app.on_key(KEYS_BY_NAME["L"], 0)
            seen.append((app.state["language"], i18n.LANG, app.toast[0]))
            app.draw()
        self.assertEqual(seen, [
            ("zh", "zh", "语言：中文"),
            ("en", "en", "Language: English"),
            ("auto", "en", "Language: Auto (English)"),
            ("zh", "zh", "语言：中文"),
        ])
        with open(remote.state_path(), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["language"], "zh")
        # the next start uses the saved choice, whatever the system says
        i18n.set_language("en")
        remote.App(fb=None, kb=None)
        self.assertEqual(i18n.LANG, "zh")
        # held key repeats do not cycle
        app.on_key(KEYS_BY_NAME["L"], 2)
        self.assertEqual(app.state["language"], "zh")

    @unittest.skipUnless(HAVE_APP, "needs Pillow and numpy")
    def test_auto_and_unknown_values_leave_the_detected_language(self):
        for saved in ("auto", "fr", 3):
            remote.save_state({"saved": [], "recent": [], "language": saved})
            i18n.set_language("zh")
            remote.App(fb=None, kb=None)
            self.assertEqual(i18n.LANG, "zh", saved)


@unittest.skipUnless(HAVE_FONT, "needs Pillow and fonts-noto-cjk")
class ScreenTest(unittest.TestCase):
    """Draw every screen; nothing may be Chinese (en), clipped or off screen."""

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
        self.shots = os.environ.get("CP0_IR_SHOTS")
        self.problems = []

    def app(self):
        app = remote.App(fb=None, kb=None)
        app.devices = [{"deviceid": i, "name": n} for i, n in enumerate(
            list(remote.CATEGORY_FOOTERS))]
        app.state["saved"] = [
            {"mid": "xm_1_231", "label": "小米 电视", "brand": "小米", "category": "电视",
             "keys": 12, "sub": "#231 · 12键"},
            {"mid": "kk_3_77", "label": "格力 空调", "brand": "格力", "category": "空调",
             "kind": "state", "sub": "#77 · 空调"},
        ]
        return app

    def draw(self, app, name):
        seen, problems = [], self.problems
        real_text, real_clip = ImageDraw.ImageDraw.text, remote.clip

        def text(d, xy, value, *args, **kw):
            seen.append(value)
            box = d.textbbox(xy, value, font=kw["font"], anchor=kw.get("anchor"))
            if box[0] < 0 or box[2] > remote.W:
                problems.append((name, "off screen", value, box))
            return real_text(d, xy, value, *args, **kw)

        def clip(face, value, maxw):
            out = real_clip(face, value, maxw)
            if out != i18n.tr(str(value)):
                problems.append((name, "clipped", i18n.tr(str(value)), out))
            return out

        with mock.patch.object(ImageDraw.ImageDraw, "text", text), \
                mock.patch.object(remote, "clip", clip):
            app.draw()
        if i18n.is_english():
            problems.extend((name, "Chinese", s) for s in seen if HAN.search(str(s)))
        if self.shots:
            os.makedirs(self.shots, exist_ok=True)
            app.last_frame.save(os.path.join(self.shots, "%s-%s.png" % (i18n.LANG, name)))

    def walk(self):
        wave = [9000, 4500] + [560, 560] * 33
        app = self.app()
        self.draw(app, "home")
        app.toast_show(i18n.tr("语言：%s") % i18n.choice_label("auto"), remote.ACCENT, 2.0)
        self.draw(app, "home-language")
        app.toast = ("", 0.0, remote.FG)
        for flow in ("manual", "autotest", "automatch"):
            app.flow = flow
            app.go("types")
            app._build_items()
            self.draw(app, "types-" + flow)
        app.type_query = "mi" if i18n.is_english() else "xm"
        app._build_items()
        self.assertTrue(app.items)
        self.draw(app, "types-search")
        tv = app.devices[0]
        app.device = tv
        app.brands = [{"brandid": i, "name": n} for i, n in enumerate(("小米", "海信", "创维", "华为", "TCL"))]
        app.go("brands")
        app.items = app._brand_items()
        self.draw(app, "brands")
        app.query, app.searching = "zzz", True
        app.items = app._brand_items()
        self.draw(app, "brands-none")
        app.query = ""
        for n, msg in enumerate(("设备没联网，码库读不到", "码库服务器没响应（网络通但连不上）")):
            app.items, app.error = [], i18n.tr(msg)
            self.draw(app, "error-%d" % n)
            self.assertNotEqual(app._error_headline(), "读取失败")
        app.error = None

        app.brand = app.brands[0]
        app.groups = [
            {"kind": "pulse", "keysetids": ["xm_1_1", "xm_1_2"], "power": "x", "power_key": "power"},
            {"kind": "pulse", "keysetids": ["xm_1_3"], "power": None},
            {"kind": "state", "keysetids": ["xm_1_4"]},
        ]
        app.go("groups")
        app.items = app._group_items()
        for app.sel in range(len(app.items)):
            self.draw(app, "groups-%d" % app.sel)

        # pairing
        base = {"groups": app.groups, "i": 0, "sent": 0, "firing": False, "err": None,
                "candidates": [{"kid": "xm_1_1"}] * 3, "cur_key": "vol+", "buckets": [1, 2],
                "bucket_idx": 0, "ac_toggle": 0, "history": []}
        app.go("autotest")
        for stage in ("loading_power", "loading_refine", "power", "refine", "verify"):
            for sent, firing in ((0, False), (2, False), (1, True)):
                app.autotest = dict(base, stage=stage, sent=sent, firing=firing)
                self.draw(app, "pair-%s-%d%d" % (stage, sent, firing))
        app.autotest = dict(base, stage="power", i=2, sent=1)
        self.draw(app, "pair-ac")
        app.go("autotest_fallback")
        self.draw(app, "pair-fallback")

        # match
        app.go("match")
        for stage, extra in (("listen", {"remain": 12}), ("scanning", {}), ("refine_load", {}),
                             ("refine_listen", {"remain": 8, "cur_key": "vol+", "candidates": [1, 2]}),
                             ("done", {"err": "当前品牌码库里没有相同波形"}),
                             ("done", {"cands": [(93, 0, app.groups[0], app.brand, app.groups),
                                                 (80, 2, app.groups[2], app.brand, app.groups)]})):
            app.match = dict(extra, stage=stage)
            self.draw(app, "match-%s-%d" % (stage, len(extra.get("cands", ()))))
        if not irlearn.list_learned():
            for t in ("电视", "空调", "风扇", "灯泡", "空气净化器", "热水器", "电饭煲", "投影仪", "单反"):
                irlearn.import_remote("R " + t, t, [("power", 38000, wave, None)])
        app.open_my_learned()
        for cur in range(len(app.my_tabs)):
            app.my_tab = cur
            app._my_apply_tab()
            self.draw(app, "mylearned-tab%d" % cur)
            shown = [i for i, _x, _w in app._my_tab_layout()[0]]
            if cur not in shown:
                self.problems.append(("mylearned-tab%d" % cur, "tab hidden", app.my_tabs[cur]))
        app.flip = fl = {"stage": "setup", "results": [], "codes": [], "left": 0, "sel": 0, "view": 0}
        app.go("flipper")
        self.draw(app, "flip-setup")
        fl.update(source="/home/pi/Flipper-IRDB-main.zip", err=i18n.tr("安装失败：%s") % "No space left on device")
        self.draw(app, "flip-setup-zip")
        for step in (("fetch", 9), ("index", 64)):
            fl.update(stage="install", progress=step)
            self.draw(app, "flip-install-" + step[0])
        for stage in ("listen", "paused"):
            fl.update(stage=stage, err=None)
            self.draw(app, "flip-%s" % stage)
        fl.update(codes=[1, 2, 3], left=2, results=[
            {"label": n, "type": t, "hits": h, "keys": k} for n, t, h, k in (
                ("Samsung BN59-01315A", "电视", 3, 45), ("Samsung UE40", "电视", 3, 38),
                ("Samsung HW-K360", "功放", 2, 21), ("Samsung AR12", "空调", 1, 9),
                ("LG SK10Y", "自定义", 1, 30), ("Other", "电视", 1, 3))])
        for stage in ("paused", "listen"):
            fl["stage"] = stage
            self.draw(app, "flip-results-" + stage)
        app.flip = None
        app.match = {"timings": wave}
        app.go("match_next")
        self.draw(app, "match-next")

        # remotes of every category
        labels = list(remote.IR_LABELS)
        for dev in app.devices + [{"deviceid": 99, "name": "电视"}]:
            app.device, app.group = dev, app.groups[0]
            names = remote.CATEGORY_KEY_ORDER.get(dev["name"], labels)
            names = labels if dev["deviceid"] == 99 else [n for n in names if not HAN.search(n)]
            app._apply_table({"names": names, "freq": 38000, "kid": "xm_1_1"})
            app.go("remote")
            for page in range(0, len(app.ir_keys), remote.GRID_PER_PAGE):
                app.grid_sel = page
                self.draw(app, "remote-%02d-%d" % (dev["deviceid"], page // 9))
        app.group = None
        ac = mock.Mock(summary=lambda s: kkac.AcConfig.summary(ac, s),
                       mode=lambda m: {"name": kkac.MODE_NAMES[m]},
                       initial_state=lambda: {"power": 0, "mode": 4, "temperature": 26, "fanSpeed": 2})
        app._install_ac({"cfg": ac, "kid": "xm_3_1", "freq": 38000})
        self.draw(app, "remote-ac")
        app.ac = None

        # save and rename dialogs
        app._save_pending = {"entry": {"mid": "xm_1_9"}, "conflict": app.state["saved"][0], "sel": 1}
        app.go("save_confirm")
        self.draw(app, "save-confirm")
        app._open_rename_item({"kind": "saved_model", "label": "客厅·小米 电视", "data": {"id": "x"}})
        self.draw(app, "rename")

        # learning
        app.open_learn_types()
        self.draw(app, "learn-types")
        folder = os.path.join(irlearn.DATA_DIR, "Flipper")
        os.makedirs(os.path.join(folder, "ACs"), exist_ok=True)
        with open(os.path.join(folder, "Samsung_BN59-01315A_Smart_TV.ir"), "w") as fh:
            fh.write("Filetype: IR signals file\nVersion: 1\n")
            for key, n in (("Power", 2), ("Vol_up", 7), ("Vol_dn", 11), ("Ch_next", 18), ("Ok", 104),
                           ("Up", 96), ("Down", 97), ("Left", 101), ("Right", 98), ("Netflix", 243)):
                fh.write("#\nname: %s\ntype: parsed\nprotocol: Samsung32\naddress: 07 00 00 00\n"
                         "command: %02X 00 00 00\n" % (key, n))
        app.state["import_dir"] = folder
        with mock.patch("flipper_ir.volumes", lambda: ["/media/usb0"]):
            app.open_import()
        self.draw(app, "import-0")
        app.sel = len(app.items) - 1
        self.draw(app, "import-1")
        app._activate()
        self.draw(app, "import-done")
        app.toast = None
        app._activate()
        app.grid_sel = 9
        self.draw(app, "import-remote")
        app.open_import()
        app._import_open_dir(os.path.join(folder, "ACs"))
        self.draw(app, "import-empty")
        name = irlearn.new_remote("电视机顶盒")
        irlearn.store_key("音量+", wave, 38000, name)
        irlearn.store_single("灯光", wave)
        app.go("learn")
        for stage, extra in (("waiting", {"remain": 9, "retries": 2}), ("captured", {"desc": irlearn.describe(wave), "next_key": "音量-"}),
                             ("saved", {}), ("idle", {}), ("paused", {"err": "未收到信号"}),
                             ("save_failed", {"err": i18n.tr("保存失败：%s") % "disk full"})):
            app.learn = dict(extra, stage=stage, key="音量+", type="电视", remote=name)
            self.draw(app, "learn-" + stage)
        app.learn = {"stage": "waiting", "key": "", "type": "电视"}
        self.draw(app, "learn-all-done")
        app.learn = None
        rems = app._qlearn_existing_remotes()
        keys = [("vol+", "音量+"), ("power", "电源")]
        app.go("quick_learn")
        for direct in (False, True):
            for stage in ("waiting", "paused", "captured", "dest", "name_single", "pick_remote", "pick_key", "restore"):
                app.qlearn = {"stage": stage, "direct": direct, "remain": 9 if stage == "waiting" else None,
                              "timings": wave, "desc": irlearn.describe(wave), "remotes": rems, "rem_sel": 0,
                              "keys": keys, "key_sel": 0, "slots": {"vol+": "6"}, "overridden": {"vol+"},
                              "err": "没收到信号 · 按 4 重录" if stage == "paused" else None}
                self.draw(app, "qlearn-%s-%d" % (stage, direct))
        app.open_my_learned()
        for app.sel in range(len(app.items)):
            self.draw(app, "my-%d" % app.sel)
        app.go("home")

        # every static or templated message as a toast
        if i18n.is_english():
            for n, source in enumerate(MESSAGES):
                if "%" in source or len(source) > 8:
                    text = re.sub(r"%[sr]", "Vol+", i18n.tr(source))
                    text = re.sub(r"%d", "12", text).replace("%.1f", "12.3").strip()
                    width = remote.fit_font(9, True, text, 302).getlength(text)
                    if width > 302:
                        self.problems.append(("toast", "too wide", text, width))

    def test_english(self):
        with lang("en"):
            self.walk()
        self.assertEqual(self.problems, [], "\n".join(map(str, self.problems)))

    def test_chinese_screens_still_draw(self):
        with lang("zh"):
            self.walk()


if __name__ == "__main__":
    unittest.main()
