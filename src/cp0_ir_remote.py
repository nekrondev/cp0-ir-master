#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright 2026 RealOuO; modifications Copyright 2026 wl4s5n (Apache-2.0).
# Modified: redesigned 2x2 home, manual multi-key pairing, key-ID match,
# raw IR learning & per-key overrides, categorized My Remotes, and ergonomics.
"""IR Master（红外大师）—— CardputerZero 原生全能红外遥控。

直写 /dev/fb0（320x170 RGB565），直读 /dev/input/event*，不经过浏览器/合成器。
码库来自同目录 miir.py（小米米家码库），发射走 /dev/lirc0。

流程与米家配遥控器一致：设备类型 → 品牌 → 方案组（试发电源码）→ 遥控器。
小米码库里没有型号名称，一个品牌下的候选码表被分成若干方案组，
每组共用一条电源码，试发有反应即选中该组。

键位按 cardputer.cc 官方键盘文档：
  * 屏幕正对数字键 4~8，底部五个快捷键中心 X = 49/105/161/217/273，Y = 153
  * 非输入状态下 F/Z/X/C 直接当方向键用
"""

import ctypes as C
import fcntl
import json
import mmap
import os
import select
import shutil
import signal
import struct
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import i18n  # noqa: E402
from i18n import tr  # noqa: E402
import miir
import irlearn  # 红外学习：把原遥控器信号录进自己的码库
import flipper_db  # noqa: E402
import flipper_ir  # noqa: E402
import kkac  # noqa: E402
import cp0_pinyin  # noqa: E402

# ---------------------------------------------------------------- 常量

W, H = 320, 170

BG = "#0b1016"
PANEL = "#121b23"
CARD = "#15212b"
CARD_BORDER = "#243645"
FG = "#e6eef4"
DIM = "#7d8fa0"
ACCENT = "#ff7a45"
ACCENT_SOFT = "#2a1d14"
ACCENT_TXT = "#ff9a6a"
CYAN = "#4cc9f0"
CYAN_BG = "#122936"
GREEN = "#4ade80"
GREEN_BG = "#122b20"
DANGER = "#ff5470"
SEL_TXT = "#0b1016"

FBIOGET_VSCREENINFO = 0x4600
FBIOGET_FSCREENINFO = 0x4602
EVIOCGRAB = 0x40044590
EV_KEY = 1

FONT_REG = [
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 0),
    ("/System/Library/Fonts/PingFang.ttc", 0),
    ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
]
FONT_BOLD = [
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 2),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 0),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
    ("/System/Library/Fonts/PingFang.ttc", 1),
    ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
]

# tca8418 上报标准 PC 键码
KEYS = {
    1: "ESC", 14: "BACKSPACE", 15: "TAB", 28: "ENTER", 57: "SPACE",
    103: "UP", 105: "LEFT", 106: "RIGHT", 108: "DOWN",
    16: "Q", 17: "W", 18: "E", 19: "R", 20: "T", 21: "Y", 22: "U", 23: "I",
    24: "O", 25: "P", 30: "A", 31: "S", 32: "D", 33: "F", 34: "G", 35: "H",
    36: "J", 37: "K", 38: "L", 44: "Z", 45: "X", 46: "C", 47: "V", 48: "B",
    49: "N", 50: "M", 2: "1", 3: "2", 4: "3", 5: "4", 6: "5", 7: "6",
    8: "7", 9: "8", 10: "9", 11: "0",
}

# 红外功能名 -> 中文标签（码库里的键名不统一，大小写不敏感匹配，其余原样显示）
IR_LABELS = {
    "power": "电源", "power_off": "关机", "poweroff": "关机", "poweron": "开机",
    "power 2": "电源2", "on": "开机", "off": "关机",
    "vol+": "音量+", "vol-": "音量-", "volume_up": "音量+", "volume_down": "音量-",
    "volume+": "音量+", "volume-": "音量-", "volup": "音量+", "voldown": "音量-",
    "mute": "静音", "muting": "静音",
    "up": "上", "down": "下", "left": "左", "right": "右", "ok": "确定",
    "back": "返回", "home": "主页", "menu": "菜单", "exit": "退出",
    "input": "信号源", "source": "信号源", "tv_av": "信号源", "video": "信号源",
    "ch+": "频道+", "ch-": "频道-", "channel_up": "频道+", "channel_down": "频道-",
    "last": "回看", "livetv": "直播", "sound_channel": "声道",
    "play": "播放", "pause": "暂停", "stop": "停止", "eject": "出仓",
    "prev": "上一曲", "previous": "上一曲", "next": "下一曲",
    "forward": "快进", "rewind": "快退", "ff": "快进", "rew": "快退",
    "info": "信息", "osd": "信息", "guide": "指南", "settings": "设置", "setup": "设置",
    "subtitle": "字幕", "caption": "字幕", "audio": "声道", "display": "显示", "text": "图文",
    "red": "红", "green": "绿", "yellow": "黄", "blue": "蓝", "dark green": "深绿",
    "fan_speed": "风速", "wind_speed": "风速", "stalls": "风速",
    "fanspeed+": "风速+", "fanspeed-": "风速-", "wind_type": "风类",
    "shake_wind": "摇头", "swing": "摆风", "anion": "负离子", "atomization": "雾化",
    "temp_up": "温度+", "temp_down": "温度-", "temperature_up": "温度+", "temperature_down": "温度-",
    "temp+": "温度+", "temp-": "温度-",
    "mode": "模式", "smart_mode": "智能", "automatic": "自动", "rapidly": "强力", "force": "强力",
    "timer": "定时", "timer+": "定时+", "timer-": "定时-", "timer set up": "定时",
    "sleep": "睡眠", "night": "夜间", "light": "灯光", "led lights": "灯光", "bright": "明亮",
    "brightness+": "亮度+", "brightness-": "亮度-",
    "clr temp+": "色温+", "clr temp-": "色温-", "color temperature segment": "色温",
    "night light": "夜灯", "warm light": "暖光", "cold light": "冷光", "mixed light": "混光",
    "auxiliary light source": "辅光", "continuous light": "常亮",
    "100 brightness": "100%亮", "50 brightness": "50%亮", "20 brightness": "20%亮",
    "timing 10": "定时10分", "timing 30": "定时30分", "timing 60": "定时60分", "timing 1 minute": "定时1分",
    "negative oxygen ions": "负离子", "humidification": "加湿", "fog volume": "雾量",
    "constant humidity": "恒湿", "uv sterilization": "紫外杀菌", "disinfection": "杀菌",
    "child_lock": "童锁",
    "reservation": "预约", "appointment bath": "预约浴", "medium temperature insulation": "中温保温",
    "low power": "低功率", "summer": "夏季", "winter": "冬季", "wash by person": "单人洗",
    "dynamic night power": "夜电", "speed semi-bile": "半胆速热", "speed hot all gallbladder": "全胆速热",
    "hwm": "热水", "set": "设置", "time": "时间", "function": "功能",
    "shutter": "快门", "delay": "延时", "p_near": "近焦", "p_away": "远焦", "playlist": "播放表",
    "start": "开始", "cook": "开始", "keep_warm": "保温", "warm": "保温", "cancel": "取消",
    "tune-up": "调台+", "tune-down": "调台-", "direct": "直通", "memory": "记忆",
    "t_mode": "调谐", "skip back": "回跳", "magnetic tape": "磁带", "home_thx": "THX",
    "cd": "CD", "am": "AM", "fm": "FM",
    "keystone+": "梯形+", "keystone-": "梯形-", "keystone": "梯形", "aspect": "画面比",
    "aspect ratio": "画面比", "3d settings": "3D", "3d": "3D",
    "digital zoom+": "放大", "digital zoom-": "缩小", "zoom_up": "放大", "zoom_down": "缩小",
    "page_up": "上翻页", "page_down": "下翻页", "blank": "黑屏", "eco blank": "节能黑屏",
    "av mute": "音画静", "pic muting": "黑屏", "audio muting": "静音",
    "focus+": "对焦+", "focus-": "对焦-", "focus": "对焦", "auto sync": "同步",
    "resync": "同步", "computer": "电脑", "vga": "VGA", "hdmi1": "HDMI1", "pc": "PC",
    "source search": "信号源", "esc": "返回", "help": "帮助", "reset": "重置",
    "pip": "画中画", "contrast+": "对比+", "contrast-": "对比-", "list": "列表",
    "eco": "节能", "energy save": "节能", "favorite": "收藏", "epg": "节目单",
    "tv": "电视", "av": "AV", "hdmi": "HDMI", "usb": "USB", "zoom": "缩放",
    "freeze": "冻结", "sound mode": "音效", "shortcuts": "快捷", "ptt": "点动",
    "cloud assistant": "语音", "16:9": "16:9", "4:3": "4:3",
    "channel list": "频道表", "return": "返回", "backspace": "退格",
    "smart": "智能", "apps": "应用", "netflix": "Netflix", "youtube": "YouTube",
}


def ir_label(name):
    """键名 -> 中文展示标签（兼容大小写与前后空白）。"""
    if name in IR_LABELS:
        return IR_LABELS[name]
    norm = str(name).strip().lower()
    return IR_LABELS.get(norm, str(name).strip() or str(name))


IR_ORDER = [
    "power", "poweron", "power_off", "vol+", "vol-", "mute", "ch+", "ch-",
    "up", "down", "left", "right", "ok", "back", "home", "menu", "exit",
    "input", "source", "tv_av", "play", "pause", "stop", "eject", "ff", "rew",
    "next", "previous", "prev",
    "1", "2", "3", "4", "5", "6", "7", "8", "9", "0",
]

# 各功能面板类目的常用按键优先级（按小写规范名匹配）
CATEGORY_KEY_ORDER = {
    "风扇": ["power", "电源", "wind_speed", "风速", "fanspeed+", "风速+", "fanspeed-", "风速-",
             "shake_wind", "摇头", "wind_type", "风类", "timer", "定时", "anion", "负离子",
             "atomization", "temperature_up", "temperature_down", "mute", "energy save", "stalls"],
    "灯泡": ["power", "电源", "poweron", "brightness+", "亮度+", "brightness-", "亮度-",
             "clr temp+", "色温+", "clr temp-", "色温-", "color temperature segment",
             "night light", "夜灯", "warm light", "cold light", "mixed light", "light",
             "bright", "100 brightness", "50 brightness", "20 brightness", "automatic",
             "timing 10", "timing 30", "timing 60", "timing 1 minute", "定时"],
    "空气净化器": ["power", "电源", "automatic", "自动", "wind_speed", "风速",
                   "fanspeed+", "风速+", "fanspeed-", "风速-", "sleep", "睡眠", "night", "夜间",
                   "timer", "timer+", "timer-", "定时", "negative oxygen ions", "humidification",
                   "fog volume", "constant humidity", "rapidly", "uv sterilization",
                   "disinfection", "child_lock", "led lights", "light", "灯光", "display", "shake_wind"],
    "热水器": ["power", "电源", "temperature_up", "温度+", "temperature_down", "温度-",
               "mode", "模式", "smart_mode", "reservation", "预约", "appointment bath",
               "medium temperature insulation", "timer", "定时", "low power", "force",
               "speed semi-bile", "speed hot all gallbladder", "wash by person",
               "dynamic night power", "summer", "function", "set", "time", "ok"],
    "单反": ["shutter", "快门", "delay", "延时", "play", "回放", "pause", "stop",
             "menu", "菜单", "display", "显示", "up", "down", "left", "right", "ok",
             "p_near", "p_away", "function", "next", "previous", "playlist"],
    "电饭煲": ["power", "电源", "start", "cook", "开始", "keep_warm", "warm", "保温",
               "reservation", "预约", "mode", "模式", "cancel", "取消", "timer", "定时"],
    "空调": ["power", "电源", "temperature_up", "temp_up", "温度+", "temperature_down", "temp_down", "温度-",
             "mode", "模式", "wind_speed", "fan_speed", "风速", "swing", "上下扫风", "左右扫风",
             "sleep", "睡眠", "timer", "定时", "eco", "light"],
    "DVD": ["play", "播放", "pause", "暂停", "stop", "停止", "eject", "出仓",
            "ff", "快进", "rew", "快退", "next", "下一曲", "previous", "prev", "上一曲",
            "caption", "subtitle", "menu", "菜单"],
    "功放": ["play", "播放", "pause", "暂停", "stop", "停止", "ff", "rew",
             "tune-up", "tune-down", "cd", "am", "fm", "input", "source", "信号源",
             "direct", "osd", "t_mode", "memory", "home_thx"],
    "投影仪": ["input", "source", "信号源", "freeze", "冻结", "keystone+", "keystone-",
               "aspect", "mode", "digital zoom+", "digital zoom-", "3d settings",
               "usb", "video", "timer set up", "list"],
}

# 智能配对第 2 阶段（同电源家族内多键精筛）各设备类目的安全验证键优先级
WIZARD_VERIFY_KEYS = {
    "电视": ["ok", "vol+", "menu", "down", "back", "mute", "up", "vol-"],
    "电视机顶盒": ["ok", "vol+", "menu", "down", "back", "mute", "up"],
    "卫星电视": ["ok", "vol+", "menu", "down", "exit", "mute", "up"],
    "盒子": ["ok", "home", "vol+", "menu", "back", "down", "up"],
    "投影仪": ["ok", "menu", "vol+", "input", "source", "down", "back"],
    "DVD": ["play", "eject", "ok", "menu", "stop", "pause"],
    "功放": ["vol+", "mute", "play", "menu", "input", "up"],
    "风扇": ["wind_speed", "fanspeed+", "shake_wind", "wind_type", "timer"],
    "灯泡": ["brightness+", "clr temp+", "night light", "warm light", "brightness-"],
    "空气净化器": ["wind_speed", "fanspeed+", "automatic", "sleep", "timer"],
    "热水器": ["temperature_up", "mode", "reservation", "timer"],
    "单反": ["shutter", "delay", "play", "menu"],
    "电饭煲": ["start", "keep_warm", "mode", "reservation"],
    "空调": ["temperature_up", "mode", "wind_speed", "swing"],
}
WIZARD_DEFAULT_VERIFY_KEYS = ["ok", "vol+", "menu", "down", "back", "mode", "up"]


def pick_distinguishing_key(candidates, category=None, tested_keys=()):
    """从剩余候选码表中动态挑出最具区分度的验证键并按波形分桶。

    返回 (key_name, buckets) 或 (None, [])：
      - 只考虑把候选集切分成 >= 2 个不同波形桶的键（所有码表波形一样的键测了无意义）；
      - 按覆盖率与切分均衡度打分，桶按包含码表数降序排（最热门波形排第 1 个）。
    """
    if len(candidates) <= 1:
        return None, []
    tested_norm = {str(k).strip().lower() for k in (tested_keys or ())}
    verify_list = WIZARD_VERIFY_KEYS.get(category or "", WIZARD_DEFAULT_VERIFY_KEYS)
    best = None
    best_score = (-1.0, -1.0)
    total = float(len(candidates))

    for key_alias in verify_list:
        kn = key_alias.strip().lower()
        if kn in tested_norm:
            continue
        buckets = []
        covered = 0
        for cand in candidates:
            actual = _find_key(list(cand["keys"].keys()), (key_alias,))
            if actual is None:
                continue
            timings = cand["timings"].get(actual)
            if timings is None:
                try:
                    timings = miir.decrypt_pattern(cand["keys"][actual], cand.get("secret_key"))
                except Exception:
                    continue
                cand["timings"][actual] = timings
            if not timings or len(timings) < 6:
                continue
            covered += 1
            placed = False
            for b in buckets:
                if irlearn.same_code(b["timings"], timings, tol=0.22):
                    b["cands"].append(cand)
                    placed = True
                    break
            if not placed:
                buckets.append({
                    "key": actual,
                    "freq": cand.get("freq") or 38000,
                    "timings": timings,
                    "cands": [cand],
                })
        if len(buckets) < 2:
            continue
        buckets.sort(key=lambda b: -len(b["cands"]))
        coverage = covered / total
        # 优先高覆盖率 + 桶数适中（2~4 桶）且切分均衡的键
        max_share = len(buckets[0]["cands"]) / float(max(1, covered))
        balance = 1.0 - abs(max_share - 0.5)
        bucket_bonus = 1.0 if len(buckets) <= 4 else 0.7
        score = (round(coverage, 2), balance * bucket_bonus)
        if score > best_score:
            best_score = score
            best = (key_alias, buckets)

    return best if best is not None else (None, [])

BOTTOM_X = [49, 105, 161, 217, 273]
BOTTOM_KEYS = ["4", "5", "6", "7", "8"]
# 底栏标签与动作共用同一份定义，避免「画了按钮却没绑键」
FOOTER_LIST = ["上", "下", "选定", "返回", ""]
FOOTER_REMOTE = ["电源", "音量-", "音量+", "静音", "菜单"]

# 品牌页热门置顶：按品类给一份优先级表，码库里没有的自动跳过，
# 名称按前缀命中，能匹配「创维 C6000 贵阳广电」这类带后缀的条目。
HOT_BRANDS = {
    "空调": ["小米", "格力", "美的", "海尔", "奥克斯", "TCL", "海信", "志高"],
    "电视机顶盒": ["创维", "长虹", "华为", "九联", "中兴", "小米"],
    "电视": ["小米", "海信", "创维", "TCL", "长虹", "康佳", "索尼", "三星"],
    "盒子": ["小米", "华为", "天猫魔盒", "创维", "泰捷"],
    "风扇": ["美的", "格力", "艾美特", "先锋", "奥克斯", "戴森"],
    "功放": ["天龙", "雅马哈", "安桥", "马兰士", "索尼", "先锋"],
    "DVD": ["索尼", "飞利浦", "先锋", "松下", "万利达", "步步高"],
    "投影仪": ["明基", "爱普生", "索尼", "松下", "宏碁", "优派"],
    "灯泡": ["欧普", "松下", "夏普", "东芝", "日立"],
    "空气净化器": ["松下", "布鲁雅尔", "戴森", "大金", "亚都", "海尔"],
    "热水器": ["海尔", "美的", "万和", "阿里斯顿", "史密斯", "万家乐", "樱花"],
    "单反": ["佳能", "尼康", "索尼", "松下", "富士"],
    "电饭煲": ["小米", "美的", "苏泊尔", "九阳", "松下", "象印", "虎牌"],
}
SEARCH_MAX = 12
# 我的遥控器快捷房间前缀、快捷单键预设名
ROOM_TAGS = ("客厅", "卧室", "书房", "办公室", "餐厅", "不加前缀")
SINGLE_LABELS = ("开关", "开", "关", "模式", "档位", "灯光", "窗帘", "静音")
# 同一功能在小米码库里有多种键名，底栏按键按顺序尝试
FOOTER_ALIASES = [
    ["power", "power_off", "poweron", "on"],
    ["vol-", "volume_down", "volume-", "voldown"],
    ["vol+", "volume_up", "volume+", "volup"],
    ["mute", "muting"],
    ["menu", "settings", "setup", "home"],
]

# 按设备类目定制 4~8 五颗底栏键：每个槽是一组按优先级回退的 (标签, 别名元组)。
# 这样风扇、灯泡、热水器、DVD、盒子、单反等都有符合真实设备语义的底栏快捷键。
CATEGORY_FOOTERS = {
    "电视": [
        [("电源", ("power", "电源", "power_off", "poweron"))],
        [("音量-", ("vol-", "volume_down", "volume-", "voldown", "音量-"))],
        [("音量+", ("vol+", "volume_up", "volume+", "volup", "音量+"))],
        [("静音", ("mute", "muting", "静音")), ("信号源", ("input", "source", "tv_av", "信号源"))],
        [("菜单", ("menu", "settings", "setup", "菜单")), ("主页", ("home", "主页"))],
    ],
    "电视机顶盒": [
        [("电源", ("power", "电源", "power_off", "poweron"))],
        [("音量-", ("vol-", "volume_down", "volume-", "voldown", "音量-"))],
        [("音量+", ("vol+", "volume_up", "volume+", "volup", "音量+"))],
        [("静音", ("mute", "muting", "静音")), ("信息", ("info", "epg", "信息"))],
        [("菜单", ("menu", "settings", "setup", "菜单")), ("主页", ("home", "主页"))],
    ],
    "卫星电视": [
        [("电源", ("power", "电源", "power_off", "poweron"))],
        [("音量-", ("vol-", "volume_down", "volume-", "voldown", "音量-"))],
        [("音量+", ("vol+", "volume_up", "volume+", "volup", "音量+"))],
        [("静音", ("mute", "muting", "静音")), ("信息", ("info", "信息"))],
        [("菜单", ("menu", "settings", "菜单")), ("退出", ("exit", "back", "返回"))],
    ],
    "盒子": [
        [("电源", ("power", "电源", "power_off", "poweron"))],
        [("音量-", ("vol-", "volume_down", "volume-", "voldown", "音量-"))],
        [("音量+", ("vol+", "volume_up", "volume+", "volup", "音量+"))],
        [("主页", ("home", "主页")), ("静音", ("mute", "muting", "静音"))],
        [("菜单", ("menu", "settings", "setup", "菜单")), ("返回", ("back", "return", "返回"))],
    ],
    "DVD": [
        [("电源", ("power", "电源", "power_off", "poweron"))],
        [("播放", ("play", "播放", "播放/暂停"))],
        [("暂停", ("pause", "暂停")), ("上一曲", ("previous", "prev", "上一曲"))],
        [("停止", ("stop", "停止")), ("下一曲", ("next", "下一曲"))],
        [("出仓", ("eject", "出仓")), ("菜单", ("menu", "菜单"))],
    ],
    "功放": [
        [("电源", ("power", "电源", "power_off", "poweron"))],
        [("音量-", ("vol-", "volume_down", "volume-", "voldown", "音量-"))],
        [("音量+", ("vol+", "volume_up", "volume+", "volup", "音量+"))],
        [("静音", ("mute", "muting", "静音"))],
        [("播放", ("play", "播放", "播放/暂停")), ("信号源", ("input", "source", "cd", "信号源", "输入源")), ("菜单", ("menu", "osd", "菜单"))],
    ],
    "投影仪": [
        [("电源", ("power", "电源", "power_off", "poweron"))],
        [("信号源", ("input", "source", "source search", "video", "hdmi", "hdmi1", "usb", "信号源")), ("冻结", ("freeze", "冻结"))],
        [("音量-", ("vol-", "volume_down", "音量-")), ("梯形-", ("keystone-", "digital zoom-", "zoom_down"))],
        [("音量+", ("vol+", "volume_up", "音量+")), ("梯形+", ("keystone+", "digital zoom+", "zoom_up")), ("静音", ("mute", "audio muting", "静音"))],
        [("菜单", ("menu", "settings", "菜单")), ("冻结", ("freeze", "冻结"))],
    ],
    "风扇": [
        [("电源", ("power", "电源", "power_off", "poweron"))],
        [("风速-", ("fanspeed-", "风速-")), ("风速", ("wind_speed", "stalls", "风速"))],
        [("风速+", ("fanspeed+", "风速+")), ("风类", ("wind_type", "风类")), ("温度+", ("temperature_up", "温度+"))],
        [("摇头", ("shake_wind", "swing", "摇头")), ("负离子", ("anion", "负离子")), ("节能", ("energy save", "eco"))],
        [("定时", ("timer", "定时")), ("静音", ("mute", "静音"))],
    ],
    "灯泡": [
        [("电源", ("power", "电源", "poweron", "power 2", "light"))],
        [("亮度-", ("brightness-", "亮度-")), ("暖光", ("warm light", "20 brightness")), ("色温-", ("clr temp-", "色温-"))],
        [("亮度+", ("brightness+", "亮度+")), ("冷光", ("cold light", "100 brightness")), ("色温+", ("clr temp+", "色温+"))],
        [("色温", ("color temperature segment", "clr temp+", "mixed light", "色温+")), ("辅光", ("auxiliary light source", "bright", "light"))],
        [("夜灯", ("night light", "夜灯")), ("定时", ("timing 30", "timing 10", "timing 60", "timer", "定时")), ("自动", ("automatic", "memory"))],
    ],
    "空气净化器": [
        [("电源", ("power", "电源", "poweron"))],
        [("风速-", ("fanspeed-", "风速-")), ("风速", ("wind_speed", "风速"))],
        [("风速+", ("fanspeed+", "风速+")), ("强力", ("rapidly", "force")), ("加湿", ("humidification", "fog volume"))],
        [("自动", ("automatic", "自动")), ("睡眠", ("sleep", "睡眠")), ("夜间", ("night", "夜间"))],
        [("定时", ("timer", "timer+", "定时")), ("灯光", ("led lights", "light", "display", "灯光")), ("负离子", ("negative oxygen ions", "anion"))],
    ],
    "热水器": [
        [("电源", ("power", "电源", "poweron"))],
        [("温度-", ("temperature_down", "temp_down", "温度-")), ("低功率", ("low power", "wash by person"))],
        [("温度+", ("temperature_up", "temp_up", "温度+")), ("强力", ("force", "speed hot all gallbladder"))],
        [("模式", ("mode", "模式", "smart_mode")), ("保温", ("medium temperature insulation", "function"))],
        [("预约", ("reservation", "appointment bath", "预约")), ("定时", ("timer", "time", "定时")), ("设置", ("set", "ok"))],
    ],
    "单反": [
        [("快门", ("shutter", "快门")), ("电源", ("power", "电源"))],
        [("延时", ("delay", "延时")), ("上一曲", ("previous", "prev"))],
        [("回放", ("play", "回放")), ("暂停", ("pause", "暂停"))],
        [("菜单", ("menu", "菜单")), ("功能", ("function", "功能"))],
        [("显示", ("display", "显示")), ("停止", ("stop", "停止"))],
    ],
    "电饭煲": [
        [("电源", ("power", "电源"))],
        [("开始", ("start", "cook", "开始"))],
        [("保温", ("keep_warm", "warm", "保温"))],
        [("预约", ("reservation", "timer", "预约", "定时"))],
        [("模式", ("mode", "menu", "模式")), ("取消", ("cancel", "取消"))],
    ],
    "空调": [
        [("电源", ("power", "电源", "poweron"))],
        [("温度-", ("temperature_down", "temp_down", "temp-", "温度-"))],
        [("温度+", ("temperature_up", "temp_up", "temp+", "温度+"))],
        [("模式", ("mode", "模式"))],
        [("风速", ("wind_speed", "fan_speed", "风速")), ("扫风", ("swing", "上下扫风", "shake_wind"))],
    ],
}

# 状态型空调：每次按键按当前完整状态拼一帧（kkac.AcConfig.encode）
AC_GRID = ["ac_on", "ac_off", "ac_temp_up", "ac_temp_down",
           "ac_mode", "ac_fan", "ac_cool", "ac_heat"]
AC_LABELS = {
    "ac_on": "开机", "ac_off": "关机", "ac_temp_up": "温度+", "ac_temp_down": "温度-",
    "ac_mode": "模式", "ac_fan": "风速", "ac_cool": "制冷", "ac_heat": "制热",
}
AC_FID = {"ac_on": 1, "ac_off": 1, "ac_temp_up": 3, "ac_temp_down": 4,
          "ac_mode": 2, "ac_fan": 5, "ac_cool": 2, "ac_heat": 2}
AC_FOOTER = ["开机", "关机", "温度-", "温度+", "模式"]
AC_FOOTER_ACTIONS = ["ac_on", "ac_off", "ac_temp_down", "ac_temp_up", "ac_mode"]


def is_state_table(data):
    """按码表真实内容判定状态型，不看设备类型/品牌/文件名。

    状态型码表的 key 是 1002 状态模板 + 1518/1522 Lua 校验脚本，
    而不是 power / vol+ 这样的按键名；API 的 type=2 可作辅助判据。
    """
    keys = (data or {}).get("keys") or {}
    has_template = bool(keys.get("1002") or keys.get(1002))
    has_lua = bool(keys.get("1522") or keys.get(1522)
                   or keys.get("1518") or keys.get(1518))
    return str((data or {}).get("type") or "") == "2" or (has_template and has_lua)


GRID_COLS, GRID_ROWS = 3, 3
GRID_PER_PAGE = GRID_COLS * GRID_ROWS
GRID_SLOT_KEYS = ("Y", "U", "I", "H", "J", "K", "V", "B", "N")
# 可滚动列表里选中行放大：行高与标题字号（其余行保持原样）
ZOOM_ROW_H = 26
ZOOM_FONT = 16

# 两套彼此独立的操作：F/X/Z/C + Enter 移动并选定；YUI/HJK/VBN 直接发红外。
CURSOR_MOVES = {
    "F": -GRID_COLS, "X": GRID_COLS, "Z": -1, "C": 1,
    "W": -GRID_COLS, "S": GRID_COLS, "A": -1, "D": 1,
    "UP": -GRID_COLS, "DOWN": GRID_COLS, "LEFT": -1, "RIGHT": 1,
}
DPAD_ALIASES = {
    "up": ("up", "上"), "down": ("down", "下"),
    "left": ("left", "左"), "right": ("right", "右"),
    "ok": ("ok", "确定"),
}
# 导航型遥控器首页固定为与实体键盘 YUI/HJK/VBN 对应的九个位置，整体按三列居中。
REMOTE_LAYOUT = {
    "custom1": (0, "Y", ("自定义1", "自定义 1", "custom1", "custom_1")),
    "up": (1, "U", DPAD_ALIASES["up"]),
    "custom2": (2, "I", ("自定义2", "自定义 2", "custom2", "custom_2")),
    "left": (3, "H", DPAD_ALIASES["left"]),
    "ok": (4, "J", DPAD_ALIASES["ok"]),
    "right": (5, "K", DPAD_ALIASES["right"]),
    "custom3": (6, "V", ("自定义3", "自定义 3", "custom3", "custom_3")),
    "down": (7, "B", DPAD_ALIASES["down"]),
    "back": (8, "N", ("back", "return", "exit", "esc", "返回")),
}
REMOTE_SLOT_LABELS = {
    "custom1": "自定义1", "custom2": "自定义2", "custom3": "自定义3",
    "up": "上", "down": "下", "left": "左", "right": "右",
    "ok": "确定", "back": "返回",
}
REMOTE_SHORTCUTS = {
    key: (REMOTE_SLOT_LABELS[slot], aliases)
    for slot, (_pos, key, aliases) in REMOTE_LAYOUT.items()
}
CUSTOM_SLOT_NAMES = frozenset(
    name for slot in ("custom1", "custom2", "custom3")
    for name in REMOTE_LAYOUT[slot][2]
)
RETURN_NAMES = frozenset(REMOTE_LAYOUT["back"][2])
CHANNEL_NAMES = frozenset(("ch+", "ch-", "频道+", "频道-"))
FOOTER_NAMES = frozenset(
    [name for aliases in FOOTER_ALIASES for name in aliases] + FOOTER_REMOTE
)
PANEL_CATEGORIES = frozenset(("风扇", "灯泡", "空气净化器", "热水器", "单反", "电饭煲", "空调"))
DPAD_CATEGORIES = frozenset(("电视", "电视机顶盒", "盒子", "投影仪", "卫星电视"))


def filter_remote_keys(names):
    """过滤小米码库里的协议内部键（repeat_code、与基础键成对的 *_r 重复帧），保留原始键名。"""
    unique = list(dict.fromkeys(names or []))
    norms = {str(n).strip().lower() for n in unique}
    out = []
    for n in unique:
        low = str(n).strip().lower()
        if low == "repeat_code":
            continue
        if low.endswith("_r") and low[:-2] in norms:
            continue
        out.append(n)
    return out


def _find_key(present, aliases):
    """按精确匹配 -> 大小写/空白归一化匹配，返回码表里的真实键名。"""
    if not present:
        return None
    present_set = set(present)
    for a in aliases:
        if a in present_set:
            return a
    by_norm = {}
    for k in present:
        by_norm.setdefault(str(k).strip().lower(), k)
    for a in aliases:
        hit = by_norm.get(str(a).strip().lower())
        if hit is not None:
            return hit
    return None


def resolve_layout_mode(category, names):
    """根据真实按键与设备类目决定遥控器交互模式：

    核心原则：只要码表里包含方向键（至少 2 个 up/down/left/right），无论属于哪个类目
    都统一使用 'dpad' 导航九宫格，保证「上/下/左/右」永远固定在 U/B/H/K 物理十字位，
    避免方向键乱排造成反人类操作；真正没有方向键的设备（风扇/调光灯/净化器/热水器等）
    则走 'panel' 紧凑面板。
    """
    cleaned = filter_remote_keys(names)
    dpad_hits = sum(
        1 for key in ("up", "down", "left", "right")
        if _find_key(cleaned, DPAD_ALIASES[key]) is not None
    )
    if dpad_hits >= 2:
        return "dpad"
    if category in DPAD_CATEGORIES:
        if dpad_hits >= 1 or _find_key(cleaned, DPAD_ALIASES["ok"]) is not None:
            return "dpad"
    return "panel"


def resolve_footer(category, names):
    """按类目与当前码表实际按键解析 4~8 底栏，返回 5 项 [(显示文案, 真实键名或 None), ...]。"""
    cleaned = filter_remote_keys(names)
    spec = CATEGORY_FOOTERS.get(category)
    if spec is None:
        # 电视/默认兜底：保留固定 5 槽标签，兼容已有测试
        out = []
        for slot in range(5):
            aliases = list(FOOTER_ALIASES[slot]) + [FOOTER_REMOTE[slot]]
            out.append((FOOTER_REMOTE[slot], _find_key(cleaned, aliases)))
        return out

    keep_placeholder = category in ("电视", "电视机顶盒", "卫星电视")
    used = set()
    out = []
    for candidates in spec:
        chosen_label, chosen_key = "", None
        for label, aliases in candidates:
            hit = _find_key(cleaned, aliases)
            if hit is not None and hit not in used:
                chosen_label, chosen_key = label, hit
                used.add(hit)
                break
        if chosen_key is None and keep_placeholder and candidates:
            chosen_label = candidates[0][0]
        out.append((chosen_label, chosen_key))
    return out


def prepare_remote_view(names, category=None, footer_names=None):
    """联合计算 (layout_mode, footer_slots, ir_keys)，确保网格与底栏不出现重复按键。

    对极简面板设备（例如总共只有 3~5 个键的风扇/灯泡/热水器）：若把 5 个键全放底栏
    会导致网格全空，则底栏只保留「4 电源」，其余真实键放进居中网格，既零重复又好按。
    """
    cleaned = filter_remote_keys(names)
    mode = resolve_layout_mode(category, cleaned)
    footer_source = filter_remote_keys(footer_names) if footer_names is not None else cleaned
    footer_slots = resolve_footer(category, footer_source)
    if mode == "panel":
        bound = {k for _lbl, k in footer_slots if k}
        remaining = [
            n for n in cleaned
            if n not in bound and str(n).strip().lower() not in CHANNEL_NAMES
        ]
        if not remaining and len(cleaned) > 1 and footer_slots and footer_slots[0][1]:
            # 所有键都进了底栏：底栏只留 4 电源，其余功能放到网格，零重复
            footer_slots = [footer_slots[0], ("", None), ("", None), ("", None), ("", None)]
        elif not remaining and len(cleaned) == 1:
            footer_slots = [("", None)] * 5
    ir_keys = arrange_remote_keys(cleaned, category=category, footer_slots=footer_slots)
    return mode, footer_slots, ir_keys


def arrange_remote_keys(names, category=None, footer_slots=None):
    """按设备类目与真实码表生成 3×3 遥控网格：

    - 导航型（所有含方向键的设备：电视/盒子/机顶盒/投影仪/卫星电视/DVD/功放/带方向键灯具等）：
      首页固定为 Y/I/V 自定义、U/B/H/K 方向、J 确定、N 返回；底栏与频道键不占网格，
      扩展功能从第二页开始。
    - 功能面板型（无方向键的风扇/调光灯/空气净化器/热水器/单反/电饭煲/脉冲空调等）：
      剔除已绑在底栏 4~8 的按键避免重复，首页第 1 格起直接按该类目常用优先级紧排，
      YUI/HJK/VBN 直接对应当前页 9 个格子一键直发。
    """
    unique = filter_remote_keys(names)
    if not unique:
        return []
    mode = resolve_layout_mode(category, unique)
    bound_footer = {k for _lbl, k in (footer_slots or ()) if k}
    bound_footer_norms = {str(k).strip().lower() for k in bound_footer}
    if mode == "panel":
        prio = CATEGORY_KEY_ORDER.get(category or "", IR_ORDER)
        order = {k.strip().lower(): i for i, k in enumerate(prio)}
        custom_norms = {n.strip().lower() for n in CUSTOM_SLOT_NAMES}
        # 剔除底栏已绑定的键（如电源），避免网格和底栏重复；若剔完为空则兜底保留全部
        panel_keys = [
            name for name in unique
            if name not in bound_footer
            and str(name).strip().lower() not in bound_footer_norms
            and str(name).strip().lower() not in CHANNEL_NAMES
        ]
        if not panel_keys:
            panel_keys = [
                name for name in unique
                if str(name).strip().lower() not in CHANNEL_NAMES
            ]
        panel_keys.sort(key=lambda name: (
            1 if str(name).strip().lower() in custom_norms else 0,
            order.get(str(name).strip().lower(), 99),
            str(name),
        ))
        return panel_keys

    slots = [None] * GRID_PER_PAGE
    used = set()
    for slot, (pos, _key, aliases) in REMOTE_LAYOUT.items():
        target = _find_key(unique, aliases)
        if target is None and slot.startswith("custom"):
            target = aliases[0]               # 保留未学习的自定义格
        if target is None and slot == "back":
            target = "返回"                    # 保留 N 的位置提示
        if target is not None:
            slots[pos] = target
            used.add(target)

    fixed_norms = {name.strip().lower()
                   for _pos, _key, aliases in REMOTE_LAYOUT.values()
                   for name in aliases}
    if category in (None, "电视", "电视机顶盒", "卫星电视"):
        footer_exclude_norms = {n.strip().lower() for n in FOOTER_NAMES} | bound_footer_norms
    else:
        footer_exclude_norms = bound_footer_norms

    prio = CATEGORY_KEY_ORDER.get(category or "", IR_ORDER)
    order = {name.strip().lower(): i for i, name in enumerate(prio)}
    base_order = {name.strip().lower(): i for i, name in enumerate(IR_ORDER)}
    extras = [name for name in unique
              if name not in used
              and str(name).strip().lower() not in fixed_norms
              and str(name).strip().lower() not in footer_exclude_norms
              and str(name).strip().lower() not in CHANNEL_NAMES]
    extras.sort(key=lambda name: (
        order.get(str(name).strip().lower(), 99),
        base_order.get(str(name).strip().lower(), 99),
        str(name),
    ))
    slots.extend(extras)                      # 第二页起只放扩展功能
    return slots


def zoom_rows(count, sel, top, bottom, row_h, big_h):
    """可滚动列表的行布局：选中行放大到 big_h 并尽量居中，其余行保持 row_h。

    返回 [(下标, y, 行高)]，自上而下、不超过 bottom。
    """
    if count <= 0:
        return []
    sel = max(0, min(sel, count - 1))
    room = max(0, (bottom - top - big_h) // row_h)       # 放得下几行普通行
    after = count - 1 - sel
    above = min(sel, max(room // 2, room - after))
    below = min(after, room - above)
    rows, y = [], top
    for pos in range(sel - above, sel + below + 1):
        h = big_h if pos == sel else row_h
        rows.append((pos, y, h))
        y += h
    return rows


def default_grid_selection(keys, mode="dpad"):
    if mode == "dpad":
        ok_pos = REMOTE_LAYOUT["ok"][0]
        if len(keys) > ok_pos and keys[ok_pos] is not None:
            return ok_pos
    return next((i for i, name in enumerate(keys) if name is not None), 0)


# ---------------------------------------------------------------- 字体

_font_cache = {}


def font(size, bold=False):
    key = (size, bold)
    if key in _font_cache:
        return _font_cache[key]
    chosen = None
    for path, index in (FONT_BOLD if bold else FONT_REG):
        try:
            face = ImageFont.truetype(path, size, index=index)
            if face.getbbox("小")[2] > 0:
                chosen = face
                break
        except Exception:
            continue
    _font_cache[key] = chosen or ImageFont.load_default()
    return _font_cache[key]


def clip(face, text, maxw):
    text = tr(str(text))
    if face.getlength(text) <= maxw:
        return text
    while text and face.getlength(text + "…") > maxw:
        text = text[:-1]
    return text + "…"


def fit_font(size, bold, text, maxw, smallest=8):
    """English labels run longer: shrink the face before clip() has to cut."""
    face = font(size, bold)
    if i18n.is_english():
        text = tr(str(text))
        while size > smallest and face.getlength(text) > maxw:
            size -= 1
            face = font(size, bold)
    return face


def localized_draw(image):
    """Drawing context that translates every string on its way to the screen."""
    d = ImageDraw.Draw(image)
    if i18n.is_english():
        draw_text = d.text
        d.text = lambda xy, text, *args, **kw: draw_text(xy, i18n.polish(tr(text)), *args, **kw)
    return d


# ---------------------------------------------------------------- 帧缓冲

class Framebuffer:
    """映射 /dev/fb0，按 fb 自带 bitfield 打包像素（不硬编码 RGB565）。"""

    def __init__(self, device=None):
        device = device or os.environ.get("APPLAUNCH_LINUX_FBDEV_DEVICE", "/dev/fb0")

        class Fix(C.Structure):
            _fields_ = [
                ("id", C.c_char * 16), ("smem_start", C.c_ulong),
                ("smem_len", C.c_uint32), ("type", C.c_uint32),
                ("type_aux", C.c_uint32), ("visual", C.c_uint32),
                ("xpanstep", C.c_uint16), ("ypanstep", C.c_uint16),
                ("ywrapstep", C.c_uint16), ("line_length", C.c_uint32),
                ("mmio_start", C.c_ulong), ("mmio_len", C.c_uint32),
                ("accel", C.c_uint32), ("capabilities", C.c_uint16),
                ("reserved", C.c_uint16 * 2),
            ]

        self.fd = os.open(device, os.O_RDWR)
        var = bytearray(160)
        fcntl.ioctl(self.fd, FBIOGET_VSCREENINFO, var)
        w, h, _, _, self.xoff, self.yoff, self.bpp, _ = struct.unpack_from("8I", var)
        self.channels = [struct.unpack_from("3I", var, 32 + i * 12) for i in range(4)]
        fixbuf = bytearray(C.sizeof(Fix))
        fcntl.ioctl(self.fd, FBIOGET_FSCREENINFO, fixbuf)
        fix = Fix.from_buffer_copy(fixbuf)
        self.width, self.height, self.stride = w, h, fix.line_length
        self.mem = mmap.mmap(self.fd, fix.smem_len,
                             mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)

    def _pack(self, image):
        rgb = np.asarray(image, dtype=np.uint32)
        out = np.zeros((H, W), dtype=np.uint32)
        for index, (offset, length, _msb) in enumerate(self.channels):
            if length:
                values = rgb[:, :, index] if index < 3 else 255
                out |= ((values * ((1 << length) - 1) + 127) // 255) << offset
        n = self.bpp // 8
        return out.astype("<u2" if n == 2 else "<u4").tobytes(), n

    def show(self, image):
        raw, n = self._pack(image)
        rows = min(H, self.height)
        if self.xoff == 0 and self.stride == W * n:
            start = self.yoff * self.stride
            self.mem[start:start + rows * self.stride] = raw[:rows * self.stride]
            return
        for y in range(rows):
            start = (y + self.yoff) * self.stride + self.xoff * n
            self.mem[start:start + W * n] = raw[y * W * n:(y + 1) * W * n]

    def snapshot(self):
        return bytes(self.mem[:(H + self.yoff) * self.stride])

    def restore(self, blob):
        self.mem[:len(blob)] = blob

    def close(self):
        try:
            self.mem.close()
        finally:
            os.close(self.fd)


# ---------------------------------------------------------------- 键盘

def detect_keyboard():
    """定位真正那颗 tca8418（i2c 上的），忽略 cardputer-remote 注入的虚拟节点。"""
    try:
        with open("/proc/bus/input/devices", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    fallback = None
    for block in text.split("\n\n"):
        if "tca8418" not in block:
            continue
        node = None
        for line in block.splitlines():
            if line.startswith("H: Handlers="):
                for tok in line.split("=", 1)[1].split():
                    if tok.startswith("event"):
                        node = "/dev/input/" + tok
        if not node:
            continue
        if "i2c" in block or "/devices/platform" in block:
            return node
        fallback = fallback or node
    return fallback


def parse_events(data):
    """把 input_event 字节流解成 [(keycode, value)]，只保留按键。"""
    events = []
    for off in range(0, len(data) - 23, 24):
        _s, _us, etype, code, value = struct.unpack("<qqHHi", data[off:off + 24])
        if etype == EV_KEY and value in (0, 1, 2):
            events.append((code, value))
    return events


class Keyboard:
    """机身按键 + 远程注入键盘。

    机身按键只从 tca8418 物理节点（event4）进来。APPLaunch 传的
    APPLAUNCH_LINUX_KEYBOARD_DEVICE 是 by-path 软链，指向 cardputer-remote
    创建的 uinput 虚拟节点（event6）；桌面态这个节点由启动器/合成器体系
    占用，机身按键不直接落在上面。以前把它当主输入源，从 APPLaunch 启动
    时就会出现「界面正常、所有按键无响应」，而独立进程测试却能正常收键。

    物理节点是唯一的机身按键来源。grab 只是为了「不让桌面层吃掉按键」：
    grab 成功时 cardputer-remote 的转发线程读不到事件，虚拟节点上只剩网页
    远程注入的按键；grab 失败（被别的进程独占）时物理 fd 静默，靠虚拟节点
    兜底，不会整机无响应。两个源都可能来同一按键时按 (code,value) 去重。
    """

    def __init__(self, device=None):
        env_virt = os.environ.get("APPLAUNCH_LINUX_KEYBOARD_DEVICE")
        real = detect_keyboard()
        primary = real or device or env_virt or "/dev/input/event4"
        aux = []
        for cand in (device, env_virt):
            if not cand:
                continue
            try:
                if os.path.realpath(cand) == os.path.realpath(primary):
                    continue
            except OSError:
                continue
            if cand not in aux:
                aux.append(cand)

        self.path = primary
        self.fds = []
        self.sources = {}
        self._grabbed = []
        self._last = {}
        self.grabbed = False

        self.fd = os.open(primary, os.O_RDONLY | os.O_NONBLOCK)
        self.fds.append(self.fd)
        self.sources[self.fd] = os.path.realpath(primary)
        self.grabbed = self._grab(self.fd)
        # 补充源恒开，不再以「物理节点是否抢到独占」为条件：
        # grab 失败通常意味着别的进程把物理节点独占了，那时物理 fd 一个事件也读不到，
        # 唯一还能收到按键的就是 cardputer-remote 转发出来的虚拟节点。
        for path in aux:
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
            self.fds.append(fd)
            self.sources[fd] = os.path.realpath(path)

    def _grab(self, fd):
        try:
            fcntl.ioctl(fd, EVIOCGRAB, 1)
        except OSError:
            return False
        self._grabbed.append(fd)
        return True

    def poll(self, timeout=0.05):
        try:
            ready, _, _ = select.select(self.fds, [], [], timeout)
        except InterruptedError:
            return []
        events = []
        now = time.time()
        for fd in ready:
            try:
                batch = parse_events(os.read(fd, 24 * 64))
            except OSError:
                continue
            for code, value in batch:
                if self._duplicate(fd, code, value, now):
                    continue
                events.append((code, value))
        return events

    def _duplicate(self, fd, code, value, now):
        """同一个按键从两个源各来一次时只留第一份。

        物理节点和虚拟节点同时能收到，只发生在物理节点没被我们独占、
        而 cardputer-remote 仍在转发的情况下；两份间隔在毫秒级。
        """
        key = (code, value)
        last = self._last.get(key)
        self._last[key] = (now, fd)
        return bool(last and last[1] != fd and now - last[0] < 0.04)

    def close(self):
        for fd in self._grabbed:
            try:
                fcntl.ioctl(fd, EVIOCGRAB, 0)
            except OSError:
                pass
        for fd in self.fds:
            try:
                os.close(fd)
            except OSError:
                pass
        self.fds = []
        self.sources = {}
        self._grabbed = []
        self._last = {}
        self.grabbed = False


# ---------------------------------------------------------------- 后台任务

class Job:
    """把阻塞的网络/发射放到线程里，主循环轮询结果，避免界面卡死。"""

    def __init__(self):
        self.kind = None
        self.label = ""
        self.thread = None
        self.result = None
        self.error = None
        self.done = False
        self.lock = threading.Lock()
        self._gen = 0          # 每次 start/cancel 加一：只认自己这一轮的结果
        self._stop_event = None

    @property
    def running(self):
        with self.lock:
            return self.thread is not None and not self.done

    def cancel(self, join_timeout=0.35):
        """取消当前后台任务；若任务带有 stop_event（如 /dev/lirc1 采集），等待其释放设备。"""
        with self.lock:
            self._gen += 1
            ev = self._stop_event
            th = self.thread
            self._stop_event = None
            self.kind = None
            self.label = ""
            self.result = None
            self.error = None
            self.thread = None
            self.done = False
        if ev is not None:
            ev.set()
            if th is not None and th.is_alive() and join_timeout > 0:
                th.join(join_timeout)

    def start(self, kind, label, fn, stop_event=None):
        with self.lock:
            prev_ev = self._stop_event
            prev_th = self.thread
            self._gen += 1
            gen = self._gen
            self._stop_event = stop_event
            self.kind, self.label = kind, label
            self.result = None
            self.error = None
            self.done = False
        if prev_ev is not None:
            prev_ev.set()
            if prev_th is not None and prev_th.is_alive():
                prev_th.join(0.35)

        def runner():
            # 关键：只有还属于自己这一轮才写回，否则上一个任务跑完会覆盖新任务的结果
            try:
                value = fn()
                with self.lock:
                    if gen == self._gen:
                        self.result = value
            except Exception as exc:  # noqa: BLE001
                with self.lock:
                    if gen == self._gen:
                        self.error = str(exc)[:70] or type(exc).__name__
            finally:
                with self.lock:
                    if gen == self._gen:
                        self.done = True

        th = threading.Thread(target=runner, daemon=True)
        with self.lock:
            if gen == self._gen:
                self.thread = th
        th.start()

    def wait(self, timeout=60):
        with self.lock:
            th = self.thread
        if th is not None:
            th.join(timeout)
        with self.lock:
            return self.kind, self.result, self.error

    def take(self):
        """取走一次性结果并复位。

        只清 done 不清 thread，会让 poll_job() 每一帧都当成「刚完成」重放一遍：
        遥控页 grid_sel 被反复重置成 0（光标按了不动）、空调状态被重置、
        toast 永远不消失、state.json 每秒写 20 次。
        """
        with self.lock:
            if not self.done:
                return None
            th = self.thread
            taken = (self.kind, self.result, self.error)
            self.result = None
            self.error = None
            self.kind = None
            self.label = ""
            self.thread = None
            self._stop_event = None
            self.done = False
        if th is not None and th is not threading.current_thread():
            th.join(0)
        return taken


# ---------------------------------------------------------------- 状态

def state_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "cp0-ir-master", "state.json")


def load_state():
    path = state_path()
    bak = path + ".bak"
    for candidate, is_primary in ((path, True), (bak, False)):
        try:
            with open(candidate, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                data.setdefault("saved", [])
                data.setdefault("recent", [])
                return data
            raise ValueError("state root must be dict")
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            if is_primary:
                try:
                    if os.path.exists(path):
                        os.replace(path, path + ".corrupt")
                except OSError:
                    pass
    return {"saved": [], "recent": []}


def save_state(state):
    path = state_path()
    tmp = None
    try:
        folder = os.path.dirname(path)
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".state-", suffix=".tmp", dir=folder)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=1)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            try:
                shutil.copy2(path, path + ".bak")
            except OSError:
                pass
        os.replace(tmp, path)
        tmp = None
        return True
    except (OSError, TypeError, ValueError):
        return False
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


# ---------------------------------------------------------------- 应用

class App:
    def __init__(self, fb=None, kb=None):
        self.fb = fb
        self.kb = kb
        self.state = load_state()
        if self.state.get("language") in ("zh", "en"):    # "auto": already detected at import
            i18n.apply(self.state["language"])
        self.job = Job()
        self.running = True
        self.dirty = True
        self.toast = ("", 0.0, FG)
        self.screen = "home"
        self.home_sel = 0
        self.flow = "manual"       # manual / autotest / automatch
        self._auto_save_next = False
        self._auto_start_autotest = False
        self._match_pick_brand = False
        self.fallback_sel = 0
        self.match_next_sel = 0
        self.sel = 0
        self.view = 0
        self.items = []
        self.devices = []
        self.brands = []
        self.groups = []
        self.query = ""            # 品牌搜索词（小写字母/数字）
        self.searching = False     # 品牌页是否处于搜索输入状态
        self.type_query = ""       # 类目页顶部搜索栏关键词
        self.my_tab = 0            # 我的遥控器当前类目 Tab 下标
        self.my_tabs = ["全部"]
        self._my_all_items = []
        self._save_pending = None  # 同品牌冲突保存确认弹窗状态
        self._rename_ctx = None    # 我的遥控器快捷改名/房间标签状态
        self.qlearn = None         # 随手录单键会话状态
        self.device = None
        self.brand = None
        self.group = None
        self.keyset_pos = 0
        self.model = None
        self.learned_remote = None
        self._learned_keys = {}          # 打开自学遥控器时载入一次，连按不重复读 JSON
        self._learned_freq = 38000
        self.ir_keys = []
        self.remote_keys_all = []      # 完整可用码表；网格只是它的精简视图
        self.category = None           # 当前遥控器对应的设备类目（如「电视」「风扇」「灯泡」）
        self.layout_mode = "dpad"      # dpad / panel / ac
        self.footer_slots = None       # [(label, key_or_None), ...] x 5
        self.ac = None             # kkac.AcConfig，状态型空调专用
        self.ac_state = None
        self.freq = 38000
        self.grid_sel = 0
        self.send_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self.sending = 0
        self._remote_origin = "home"
        self.hold_key = None
        self.hold_n = 0
        self.error = None
        self.last_frame = None
        self.home_sel = 0 if self._saved_count() > 0 else 1
        self._build_items()
        self.job.start("devices", "读取设备类型", miir.devices)

    def _add_sending(self, delta):
        lock = getattr(self, "_state_lock", None)
        if lock is not None:
            with lock:
                self.sending = max(0, getattr(self, "sending", 0) + delta)
        else:
            self.sending = max(0, getattr(self, "sending", 0) + delta)
        self.dirty = True

    def _saved_count(self):
        saved = len(self.state.get("saved", [])) if isinstance(self.state, dict) else 0
        try:
            learned_rows, single_rows = irlearn.list_all_local()
            local_n = len(learned_rows) + len(single_rows)
        except Exception:
            local_n = 0
        return saved + local_n

    @staticmethod
    def _short_mid(mid):
        s = str(mid or "")
        if "_" in s:
            return "#" + s.rsplit("_", 1)[-1]
        return ("#" + s[-5:]) if s else ""

    def _commit_favorites(self, saved):
        """写盘成功才替换内存列表。改名、覆盖与删除共用一个提交点。"""
        new_state = dict(self.state, saved=saved)
        if not save_state(new_state):
            self.toast_show("收藏写入失败 · 请检查剩余空间或权限", DANGER, 3.0)
            return False
        previous = self.state.get("saved", [])
        self.state = new_state
        kept = {r.get("mid"): r.get("vendor") for r in saved}
        for r in previous:
            mid, vendor = r.get("mid"), r.get("vendor")
            if mid not in kept or (vendor and kept[mid] and kept[mid] != vendor):
                miir.unpin_remote(mid, vendor)
        return True

    def save_favorite(self, entry, replace_mid=None):
        """同 mid 保留自定义名称；覆盖其他 mid 时一起提交，避免先删后存。"""
        entry = dict(entry)
        data = entry.pop("_remote", None)
        mid = entry.get("mid")
        existing = None
        for r in self.state.get("saved", []):
            if r.get("mid") == mid:
                existing = r
                break
        if existing and not entry.pop("_force_label", False):
            if existing.get("custom_label"):
                entry["label"] = existing["label"]
                entry["custom_label"] = True
        else:
            entry.pop("_force_label", None)
        saved = [r for r in self.state.get("saved", []) if r.get("mid") not in (mid, replace_mid)]
        saved.insert(0, entry)
        try:
            created = miir.pin_remote(mid, entry.get("vendor"), data)
        except (OSError, ValueError, TypeError):
            self.toast_show("离线码表写入失败 · 收藏未更改", DANGER, 3.0)
            return False
        if self._commit_favorites(saved):
            return True
        if created:
            miir.unpin_remote(mid, created)
        return False

    def _find_saved_conflict(self, entry):
        """查找同品牌+同类目但不同 mid 的旧在线遥控器，避免列表里堆出多个同名设备。"""
        mid = entry.get("mid")
        brand = (entry.get("brand") or "").strip()
        cat = (entry.get("category") or "").strip()
        if not brand or not cat:
            return None
        for r in self.state.get("saved", []):
            if r.get("mid") == mid:
                return None
        for r in self.state.get("saved", []):
            if (r.get("brand") or "").strip() == brand and (r.get("category") or "").strip() == cat:
                return r
        return None

    def _request_save_favorite(self, entry):
        """保存入口：同 mid 原地更新；同品牌同类目不同 mid 弹覆盖/另存确认；其余直接入库。"""
        mid = entry.get("mid")
        if any(r.get("mid") == mid for r in self.state.get("saved", [])):
            if self.save_favorite(entry):
                self.toast_show(tr("已更新「%s」") % (entry.get("label") or mid)[:14], ACCENT, 2.0)
            return
        conflict = self._find_saved_conflict(entry)
        if conflict is not None:
            self._save_pending = {"entry": dict(entry), "conflict": dict(conflict), "sel": 0}
            self.go("save_confirm")
            return
        if self.save_favorite(entry):
            self.toast_show("已保存到「我的遥控器」", ACCENT, 2.2)

    def _save_confirm_key(self, name, value=1):
        if value == 2 and name not in ("4", "5", "UP", "DOWN", "F", "X"):
            return
        ctx = getattr(self, "_save_pending", None)
        if not ctx:
            self.go("remote")
            return
        if name in ("4", "UP", "F", "W"):
            ctx["sel"] = (ctx["sel"] - 1) % 3
            self.dirty = True
            return
        if name in ("5", "DOWN", "X", "S"):
            ctx["sel"] = (ctx["sel"] + 1) % 3
            self.dirty = True
            return
        if name in ("ESC", "7"):
            self._save_pending = None
            self.go("remote")
            self.toast_show("仅试用 · 未写入我的遥控器", DIM, 1.8)
            return
        if name in ("6", "ENTER"):
            choice = ctx["sel"]
            entry = dict(ctx["entry"])
            conflict = ctx["conflict"]
            if choice == 0:
                if conflict.get("custom_label"):
                    entry["label"] = conflict["label"]
                    entry["custom_label"] = True
                if not self.save_favorite(entry, replace_mid=conflict.get("mid")):
                    return
                self._save_pending = None
                self.go("remote")
                self.toast_show(tr("已覆盖旧方案「%s」") % (entry.get("label") or "")[:14], ACCENT, 2.2)
            elif choice == 1:
                if not self.save_favorite(entry):
                    return
                self._save_pending = None
                self._open_rename_item({
                    "kind": "saved_model",
                    "label": entry.get("label") or entry.get("mid"),
                    "data": {"id": entry.get("mid")},
                }, return_screen="remote")
            else:
                self._save_pending = None
                self.go("remote")
                self.toast_show("仅试用 · 未写入我的遥控器", DIM, 1.8)

    def _draw_save_confirm(self, d):
        ctx = getattr(self, "_save_pending", None) or {}
        entry = ctx.get("entry") or {}
        conflict = ctx.get("conflict") or {}
        old_name = conflict.get("label") or conflict.get("mid") or "旧方案"
        old_sub = self._short_mid(conflict.get("mid"))
        new_sub = self._short_mid(entry.get("mid"))
        self._header(d, "保存方式 · 防重复", new_sub, ACCENT)
        d.text((10, 27), clip(font(10), tr("已有同类设备：%s %s") % (old_name, old_sub), 300),
               font=font(10), fill=DIM, anchor="lt")
        opts = [
            ("覆盖旧的", tr("替换 %s %s") % (old_name[:12], old_sub)),
            ("另存为新", "加房间标签区分（如客厅/卧室）"),
            ("仅试用不保存", "不加入「我的遥控器」"),
        ]
        sel = ctx.get("sel", 0)
        for i, (t, sub) in enumerate(opts):
            y = 44 + i * 28
            active = (i == sel)
            d.rounded_rectangle((8, y, W - 8, y + 24), radius=4,
                                fill=ACCENT if active else CARD,
                                outline=ACCENT if active else CARD_BORDER)
            d.text((16, y + 12), t, font=font(11, active),
                   fill=SEL_TXT if active else FG, anchor="lm")
            d.text((W - 14, y + 12), clip(font(9), sub, 165), font=font(9),
                   fill="#4a3020" if active else DIM, anchor="rm")
        self._footer(d, ["上", "下", "确定", "跳过", ""])
        self._toast_bar(d)

    def _open_rename_item(self, item=None, return_screen="mylearned"):
        if item is None:
            item = self.items[self.sel] if self.items and self.sel < len(self.items) else None
        if not item:
            return
        cur_label = str(item.get("label") or "").strip()
        base = cur_label
        room_idx = len(ROOM_TAGS) - 1
        for i, tag in enumerate(ROOM_TAGS[:-1]):
            if cur_label.startswith(tag + "·") or cur_label.startswith(tag + " "):
                room_idx = i
                base = cur_label[len(tag) + 1:].strip()
                break
        self._rename_ctx = {
            "item": item,
            "room_idx": room_idx,
            "base": base,
            "custom": "",
            "return_screen": return_screen,
        }
        self.go("rename_item")

    def _apply_rename(self, ctx):
        item = ctx["item"]
        room = ROOM_TAGS[ctx["room_idx"]]
        text = (ctx["custom"] or ctx["base"] or "遥控器").strip()
        final_label = ("%s·%s" % (room, text)) if room != "不加前缀" else text
        kind = item.get("kind")
        if kind == "saved_model":
            mid = item["data"]["id"]
            saved = [dict(r, label=final_label, custom_label=True) if r.get("mid") == mid else r
                     for r in self.state.get("saved", [])]
            if not self._commit_favorites(saved):
                return False
            if self.model and self.model.get("id") == mid:
                self.model["name"] = final_label
        elif kind == "learned":
            old_name = item["data"]
            new_name = final_label if final_label.startswith("自学·") else ("自学·" + final_label)
            if old_name != new_name:
                if not irlearn.rename_remote(old_name, new_name):
                    self.toast_show("名称已存在或未变化", DIM, 1.8)
                    return False
        elif kind == "single":
            old_name = item["data"]
            if old_name != final_label:
                if not irlearn.rename_single(old_name, final_label):
                    self.toast_show("名称已存在或未变化", DIM, 1.8)
                    return False
        return True

    def _rename_key(self, name, value=1):
        ctx = getattr(self, "_rename_ctx", None)
        if not ctx:
            self.open_my_learned(keep_tab=True)
            return
        if value == 2 and name not in ("4", "5", "UP", "DOWN"):
            return
        if name in ("4", "UP"):
            ctx["room_idx"] = (ctx["room_idx"] - 1) % len(ROOM_TAGS)
            self.dirty = True
            return
        if name in ("5", "DOWN"):
            ctx["room_idx"] = (ctx["room_idx"] + 1) % len(ROOM_TAGS)
            self.dirty = True
            return
        if name in ("ESC", "7"):
            ret = ctx.get("return_screen") or "mylearned"
            self._rename_ctx = None
            if ret == "mylearned":
                self.open_my_learned(keep_tab=True)
            else:
                self.go(ret)
            return
        if name == "8":
            ctx["custom"] = ""
            self.dirty = True
            return
        if name == "BACKSPACE":
            if ctx["custom"]:
                ctx["custom"] = ctx["custom"][:-1]
                self.dirty = True
            return
        if name in ("6", "ENTER"):
            if not self._apply_rename(ctx):
                return
            ret = ctx.get("return_screen") or "mylearned"
            self._rename_ctx = None
            if ret == "mylearned":
                self.open_my_learned(keep_tab=True)
            else:
                self.go(ret)
            self.toast_show("已保存名称", ACCENT, 1.8)
            return
        if len(name) == 1 and name.isalnum() and len(ctx["custom"]) < 14:
            ctx["custom"] += name.upper() if name.isalpha() and not ctx["custom"] else name.lower()
            self.dirty = True

    def _draw_rename_item(self, d):
        ctx = getattr(self, "_rename_ctx", None) or {}
        room_idx = ctx.get("room_idx", 0)
        room = ROOM_TAGS[room_idx]
        text = (ctx.get("custom") or ctx.get("base") or "").strip()
        preview = ("%s·%s" % (room, text)) if room != "不加前缀" else text
        self._header(d, "改名 / 房间标签", "", ACCENT)
        d.rounded_rectangle((8, 25, W - 8, 50), radius=4, fill=CARD, outline=ACCENT)
        d.text((14, 37), clip(font(13, True), preview or "输入名称…", 292),
               font=font(13, True), fill=FG, anchor="lm")
        d.text((10, 56), "4/5 选房间前缀 · 直接打字改后缀：", font=font(9), fill=DIM, anchor="lt")
        cw, ch, gx, gy = 96, 22, 8, 6
        x0, y0 = (W - (3 * cw + 2 * gx)) // 2, 70
        for i, tag in enumerate(ROOM_TAGS):
            col, row = i % 3, i // 3
            x = x0 + col * (cw + gx)
            y = y0 + row * (ch + gy)
            sel = (i == room_idx)
            d.rounded_rectangle((x, y, x + cw, y + ch), radius=4,
                                fill=ACCENT if sel else CARD,
                                outline=ACCENT if sel else CARD_BORDER)
            d.text((x + cw // 2, y + ch // 2), tag, font=font(10, sel),
                   fill=SEL_TXT if sel else FG, anchor="mm")
        self._footer(d, ["上", "下", "保存", "取消", "清空"])
        self._toast_bar(d)

    def delete_favorite(self, mid):
        saved = self.state.get("saved", [])
        new_saved = [r for r in saved if r.get("mid") != mid]
        if len(new_saved) == len(saved):
            return False
        return self._commit_favorites(new_saved)

    # ---------------------------------------------------------- 列表数据

    def _build_items(self):
        """设备类目列表：默认完整展示全部类目；顶部搜索栏有输入时同时匹配类目与热门品牌直达。"""
        q = (getattr(self, "type_query", "") or "").strip().lower()
        if not q:
            self.items = [
                {"label": dev["name"], "sub": "", "kind": "device", "data": dev}
                for dev in self.devices
            ]
            if getattr(self, "flow", "") == "automatch":
                self.items.insert(0, {"tag": "IR", "label": "Flipper 数据库", "sub": "按任意键识别",
                                      "kind": "flipper_match", "data": None})
            return
        cat_hits = []
        brand_hits = []
        seen_brand = set()
        for dev in self.devices:
            dname = str(dev.get("name") or "")
            d_ascii = dname.lower()
            d_py = cp0_pinyin.variants(dname)
            d_en = i18n.search_key(dname)
            cscore = -1
            if d_ascii.startswith(q) or d_en.startswith(q):
                cscore = 0
            elif q in d_ascii or q in d_en:
                cscore = 1
            elif d_py and d_py[0].startswith(q):
                cscore = 2
            elif any(v.startswith(q) for v in d_py[1:]):
                cscore = 3
            if cscore >= 0:
                cat_hits.append((cscore, {
                    "tag": "类目", "label": dname, "sub": "进类目",
                    "kind": "device", "data": dev,
                }))
            for bname in HOT_BRANDS.get(dname, []):
                bkey = (bname, dname)
                if bkey in seen_brand:
                    continue
                b_ascii = bname.lower()
                b_py = cp0_pinyin.variants(bname)
                b_en = i18n.search_key(bname)
                bscore = -1
                if b_ascii.startswith(q) or b_en.startswith(q):
                    bscore = 0
                elif q in b_ascii or q in b_en:
                    bscore = 1
                elif b_py and b_py[0].startswith(q):
                    bscore = 2
                elif any(v.startswith(q) for v in b_py[1:]):
                    bscore = 3
                if bscore >= 0:
                    seen_brand.add(bkey)
                    brand_hits.append((bscore, {
                        "tag": "品牌", "label": "%s · %s" % (bname, dname),
                        "sub": "直达配对", "kind": "quick_brand",
                        "data": {"device": dev, "brand_name": bname},
                    }))
        cat_hits.sort(key=lambda x: x[0])
        brand_hits.sort(key=lambda x: x[0])
        self.items = [it for _, it in cat_hits] + [it for _, it in brand_hits]

    def _brand_items(self):
        """品牌页条目：热门置顶 + 搜索过滤。

        检索键在载入时算一次（品牌名小写 + 拼音首字母变体），
        排序按命中强度：名字前缀 > 名字包含 > 常用读音首字母 > 生僻读音首字母，
        同强度保持码库原顺序，所以「md」第一个永远是美的。
        """
        hot = self._hot_names()
        query = (self.query or "").strip().lower()
        scored = []
        for pos, brand in enumerate(self.brands):
            self._brand_keys(brand)
            score = self._brand_score(brand, query)
            if score >= 0:
                scored.append((score, pos, brand))
        pinned, used = [], set()
        for keyword in hot:
            for score, pos, brand in scored:
                name = str(brand["name"])
                if id(brand) in used or not (name == keyword or name.startswith(keyword)):
                    continue
                pinned.append({"label": name, "sub": "", "kind": "brand",
                               "hot": True, "data": brand})
                used.add(id(brand))
                break
        rest = [{"label": str(b["name"]), "sub": "", "kind": "brand", "data": b}
                for score, pos, b in sorted(scored, key=lambda t: (t[0], t[1]))
                if id(b) not in used]
        return pinned + rest

    def _hot_names(self):
        """当前设备类型的热门品牌顺序（按类型名精确匹配）。"""
        name = (self.device or {}).get("name") or ""
        return HOT_BRANDS.get(name, [])

    @staticmethod
    def _brand_keys(brand):
        """给品牌字典挂上检索键（只算一次）。"""
        if "_py" not in brand:
            brand["_ascii"] = str(brand.get("name") or "").lower()
            brand["_en"] = i18n.search_key(brand.get("name"))
            brand["_py"] = cp0_pinyin.variants(str(brand.get("name") or ""))
        return brand

    @staticmethod
    def _brand_score(brand, query):
        """命中强度，-1 = 不匹配。"""
        if not query:
            return 0
        name = brand.get("_ascii") or str(brand.get("name") or "").lower()
        english = brand.get("_en") or ""
        if name.startswith(query) or english.startswith(query):
            return 0
        if query in name or query in english:
            return 1
        pys = brand.get("_py") or []
        if pys and pys[0].startswith(query):
            return 2
        if any(v.startswith(query) for v in pys[1:]):
            return 3
        return -1

    def _group_items(self):
        out = []
        if self.groups:
            out.append({"label": "按键识码", "sub": "按一下原遥控器，自动认出哪套",
                        "kind": "automatch", "data": None})
            out.append({"label": "智能配对", "sub": "按一下发一下，逐键精筛",
                        "kind": "auto", "data": None})
        for i, g in enumerate(self.groups):
            if g.get("kind") == "state":
                label, sub = tr("方案 %d") % (i + 1), "状态型"
            else:
                label, sub = tr("方案 %d") % (i + 1), tr("%d 码") % len(g["keysetids"])
            out.append({"label": label, "sub": sub, "kind": "group", "data": g})
        # 方案列表只附带与当前设备类目一致的自学遥控器，避免「盒子 → 华为」里混进「自学·电视」。
        cur_dev = (self.device or {}).get("name") or ""
        for name, tname, nkeys in irlearn.list_learned():
            if cur_dev and tname != cur_dev:
                continue
            out.append({"label": name, "sub": tr("%d 键") % nkeys,
                        "kind": "learned", "data": name})
        return out

    def toast_show(self, text, color=FG, secs=2.0):
        self.toast = (text, time.time() + secs, color)
        self.dirty = True

    # ---------------------------------------------------------- 发射

    def _ac_press(self, action):
        """状态型空调：先改完整状态，再按状态拼一帧发射。"""
        if not self.ac:
            return
        if not self.ac.supports(action):
            # 码表里这个字段只有 1 组规则 = 不可调，别再发一帧和上一键一样的内容
            self.toast_show(tr("该码表不支持「%s」") % AC_LABELS.get(action, action), DIM, 1.4)
            return
        st = dict(self.ac_state or self.ac.initial_state())
        mode = self.ac.mode(st.get("mode", 0))
        temps = mode["temperatures"] or list(range(16, 31))
        speeds = mode["fanSpeeds"] or [0, 1, 2, 3]
        # 只允许跳到码表里真的能拼出的档位，避免「换了但发出去的帧没变」
        usable_temp = set(self.ac.usable_indexes("temp"))
        usable_fan = set(self.ac.usable_indexes("fan"))
        usable_mode = set(self.ac.usable_indexes("mode"))
        temps = [t for index, t in enumerate(temps) if index in usable_temp]
        speeds = [s for s in speeds if s in usable_fan]
        modes = [m for m in self.ac.modes if m["value"] in usable_mode]
        if not temps:
            temps = [st.get("temperature", 26)]
        if not speeds:
            speeds = [st.get("fanSpeed", 0)]
        if not modes:
            modes = self.ac.modes[:1]
        if action == "ac_off":
            st["power"] = 1
        else:
            # 调温/换模式/换风速都先开机，与实体遥控一致
            st["power"] = 0
        if action == "ac_temp_up":
            cur_t = st.get("temperature", temps[0])
            pos = temps.index(cur_t) if cur_t in temps else min(
                range(len(temps)), key=lambda i: abs(temps[i] - cur_t))
            st["temperature"] = temps[min(len(temps) - 1, pos + 1)]
        elif action == "ac_temp_down":
            cur_t = st.get("temperature", temps[0])
            pos = temps.index(cur_t) if cur_t in temps else min(
                range(len(temps)), key=lambda i: abs(temps[i] - cur_t))
            st["temperature"] = temps[max(0, pos - 1)]
        elif action == "ac_mode":
            idx = next((i for i, m in enumerate(modes)
                        if m["value"] == st.get("mode")), 0)
            nxt = modes[(idx + 1) % len(modes)]
            st["mode"] = nxt["value"]
            nxt_temps = [t for i, t in enumerate(nxt["temperatures"] or [])
                         if i in usable_temp] or (nxt["temperatures"] or [])
            if nxt_temps:
                # 换模式时保持温度，只有当前温度不被新模式支持才回落
                keep = st.get("temperature")
                st["temperature"] = keep if keep in nxt_temps else nxt_temps[0]
            nxt_speeds = [s for s in (nxt["fanSpeeds"] or [])
                          if s in usable_fan] or (nxt["fanSpeeds"] or [])
            if nxt_speeds and st.get("fanSpeed") not in nxt_speeds:
                st["fanSpeed"] = nxt_speeds[0]
        elif action == "ac_fan":
            cur = st.get("fanSpeed")
            idx = speeds.index(cur) if cur in speeds else 0
            st["fanSpeed"] = speeds[(idx + 1) % len(speeds)]
        elif action in ("ac_cool", "ac_heat"):
            target_mode = 0 if action == "ac_cool" else 1
            nxt = next((m for m in modes if m["value"] == target_mode), None)
            if nxt is None:
                self.toast_show(tr("该码表不支持「%s」") % AC_LABELS.get(action, action), DIM, 1.4)
                return
            st["mode"] = nxt["value"]
            nxt_temps = [t for i, t in enumerate(nxt["temperatures"] or [])
                         if i in usable_temp] or (nxt["temperatures"] or [])
            if nxt_temps:
                keep = st.get("temperature")
                st["temperature"] = keep if keep in nxt_temps else nxt_temps[0]
            nxt_speeds = [s for s in (nxt["fanSpeeds"] or [])
                          if s in usable_fan] or (nxt["fanSpeeds"] or [])
            if nxt_speeds and st.get("fanSpeed") not in nxt_speeds:
                st["fanSpeed"] = nxt_speeds[0]
        self.ac_state = self.ac.normalize(st, AC_FID.get(action, 1))
        self.dirty = True
        self.send_ir(action)

    def _ac_send(self, action):
        # 主循环按键顺序提交。编码也必须排队，否则慢帧会覆盖后来的设定。
        if not hasattr(self, "_ac_worker"):
            self._ac_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ir-ac")
        fid = AC_FID.get(action, 1)
        state, freq, cfg = dict(self.ac_state), self.freq, self.ac
        request = object()
        with self._state_lock:
            self._ac_request = request
            self._ac_status = "目标"
        self._add_sending(1)

        def runner():
            try:
                timings = cfg.encode(state, fid)
                with self.send_lock:
                    miir.transmit(freq, timings)
                label = AC_LABELS.get(action, action)
                if action in ("ac_temp_up", "ac_temp_down"):
                    label = tr("温度 %d℃") % state["temperature"]
                status, toast = "已发", (tr("已发送 %s") % label, time.time() + 1.6, ACCENT)
            except Exception as exc:  # noqa: BLE001
                status, toast = "失败", (tr("编码/发射失败: %s") % str(exc)[:42],
                                         time.time() + 3.0, DANGER)
            with self._state_lock:
                if self.ac is cfg and self._ac_request is request:
                    self._ac_status = status
                    if self.screen == "remote":
                        self.toast = toast
            self._add_sending(-1)

        self._ac_worker.submit(runner)

    def send_ir(self, name):
        if getattr(self, "learned_remote", None):
            self._send_learned(name)
            return
        if self.ac:
            self._ac_send(name)
            return
        if not self.model:
            return
        if self.job.running:
            self.toast_show("正在加载，稍候…", DIM, 1.2)
            return
        mid, vendor = self.model["id"], self.model.get("vendor")
        names = tuple(self.remote_keys_all)
        label = ir_label(name)
        self._add_sending(1)

        def runner():
            try:
                with self.send_lock:
                    ov_freq, ov_timings = irlearn.get_override(mid, name, names)
                    if ov_timings:
                        irlearn.play(freq=ov_freq, timings=ov_timings)
                        self.toast = (tr("已发送 %s (补录)") % label,
                                      time.time() + 1.6, ACCENT)
                        return
                    freq, timings = miir.timing(mid, name, vendor)
                    miir.transmit(freq, timings)
                self.toast = (tr("已发送 %s · %d 段") % (label, len(timings)),
                              time.time() + 1.6, ACCENT)
            except Exception as exc:  # noqa: BLE001
                self.toast = (tr("发送失败: %s") % str(exc)[:42], time.time() + 3.0, DANGER)
            finally:
                self._add_sending(-1)

        threading.Thread(target=runner, daemon=True).start()

    # ---------------------------------------------------------- 导航

    def go(self, screen):
        self.screen = screen
        self.sel = 0
        self.view = 0
        self.hold_key, self.hold_n = None, 0
        self.dirty = True

    def open_home(self):
        self.job.cancel()
        self.flow = "manual"
        self._auto_start_autotest = False
        self._match_pick_brand = False
        self._auto_save_next = False
        self.home_sel = 0 if self._saved_count() > 0 else 1
        self.go("home")

    def open_types(self, flow="manual"):
        self.flow = flow
        self._auto_start_autotest = (flow == "autotest")
        self._match_pick_brand = False
        self._quick_brand_target = None
        self.type_query = ""
        self._build_items()
        self.go("types")
        if not self.devices and not self.job.running:
            self.job.start("devices", "读取设备类型", miir.devices)

    def _key_types(self, name, value):
        """类目页顶部搜索栏：保留完整类目，直接按字母即可筛类目或热门品牌直达。"""
        if name in ("UP", "DOWN"):
            step = self._hold_step(name) * (-1 if name == "UP" else 1)
            last = max(0, len(self.items) - 1)
            self.sel = max(0, min(last, self.sel + step))
            self._clamp_view()
            self.dirty = True
            return
        if value == 2:
            return
        if name == "ESC":
            if self.type_query:
                self.type_query = ""
                self._build_items()
                self.sel = 0
                self.view = 0
                self.dirty = True
            else:
                self._back()
        elif name == "TAB":
            if self.type_query:
                self.type_query = ""
                self._build_items()
                self.sel = 0
                self.view = 0
                self.dirty = True
        elif name == "ENTER":
            self._activate()
        elif name == "BACKSPACE":
            if self.type_query:
                self.type_query = self.type_query[:-1]
                self._build_items()
                self.sel = 0
                self.view = 0
                self.dirty = True
        elif len(name) == 1 and name.isalnum() and len(self.type_query) < SEARCH_MAX:
            self.type_query += name.lower()
            self._build_items()
            self.sel = 0
            self.view = 0
            self.dirty = True

    def _home_activate(self, idx):
        if idx == 0:
            self.open_my_learned()
        elif idx == 1:
            self.open_types("autotest")
        elif idx == 2:
            self.open_types("automatch")
        elif idx == 3:
            self.open_learn_types()

    def _key_home(self, name, value=1):
        repeat = (value == 2)
        if name in ("4", "5", "6", "7", "8"):
            if repeat:
                return
            slot = int(name) - 4
            if slot < 4:
                self.home_sel = slot
                self._home_activate(slot)
            else:
                self.open_types("manual")
            return
        if name in ("F", "W", "UP"):
            if self.home_sel >= 2:
                self.home_sel -= 2
                self.dirty = True
        elif name in ("X", "S", "DOWN"):
            if self.home_sel < 2:
                self.home_sel += 2
                self.dirty = True
        elif name in ("Z", "A", "LEFT"):
            if self.home_sel % 2 == 1:
                self.home_sel -= 1
                self.dirty = True
        elif name in ("C", "D", "RIGHT"):
            if self.home_sel % 2 == 0:
                self.home_sel += 1
                self.dirty = True
        elif name == "ENTER":
            if not repeat:
                self._home_activate(self.home_sel)
        elif name == "L":
            if not repeat:
                self._cycle_language()
        elif name == "ESC":
            if not repeat:
                self.running = False

    def _cycle_language(self):
        """界面语言：自动（跟随系统）→ 中文 → English，保存后立即生效。"""
        current = self.state.get("language")
        current = current if current in i18n.CHOICES else "auto"
        choice = i18n.CHOICES[(i18n.CHOICES.index(current) + 1) % len(i18n.CHOICES)]
        self.state["language"] = choice
        save_state(self.state)
        i18n.apply(choice)
        self.toast_show(tr("语言：%s") % i18n.choice_label(choice), ACCENT, 2.0)
        self.dirty = True

    def open_brands(self, device):
        self.device = device
        self.category = device.get("name")
        self.brands = []
        self.items = []
        self.query, self.searching = "", False
        self.go("brands")
        self.job.start("brands", "读取品牌", lambda: miir.brands(device["deviceid"]))

    def open_groups(self, brand):
        self.brand = brand
        if self.device:
            self.category = self.device.get("name")
        self.groups = []
        self.items = []
        self.go("groups")
        self.job.start("tree", "读取方案",
                       lambda: miir.brand_tree(self.device["deviceid"], brand["brandid"]))

    # ---------------------------------------------------------- 自动试码

    # ---------------------------------------------------------- 智能配对（手机同款人控多键精筛）

    def start_autotest(self):
        """手机同款人控配对：按 Enter/5 才发码，6 有响应 / 7 无响应 / 4 上一步；
        电源命中后若同组有多套码表，动态按类目选最具区分度的键做多轮精筛。
        """
        if not self.groups:
            self.toast_show("没有可配对的方案", DIM, 1.4)
            return
        self.autotest = {
            "stage": "power",
            "groups": list(self.groups),
            "i": 0,
            "sent": 0,
            "firing": False,
            "err": None,
            "history": [],
            "matched_group": None,
            "candidates": [],
            "tested_keys": set(),
            "cur_key": None,
            "buckets": [],
            "bucket_idx": 0,
            "ac_toggle": 0,
        }
        # 对 others 脉冲类目（无预带 power 密文，如投影仪/盒子/风扇/灯泡/热水器等），
        # 先在后台加载前 12 套码表并按电源波形去重分桶，确保体验和电视完全一致。
        has_power = any(g.get("kind") == "pulse" and g.get("power") for g in self.groups)
        has_state = any(g.get("kind") == "state" for g in self.groups)
        self.go("autotest")
        if not has_power and not has_state:
            self.autotest["stage"] = "loading_power"
            self.job.start("wizard_prep", "整理候选电源码", self._wizard_prep_others)

    def _wizard_prep_others(self):
        """后台加载 others 脉冲码表（最多 12 套）并按电源波形去重分桶。"""
        buckets = []
        cat = self._category_name()
        power_aliases = ("shutter", "power", "poweron", "power_off") if cat == "单反" else (
            "power", "poweron", "power_off", "on", "shutter"
        )
        for g in self.groups[:12]:
            kid = (g.get("keysetids") or [None])[0]
            if not kid:
                continue
            vendor = g.get("vendor")
            try:
                data = miir.remote(kid, vendor) if vendor else self._fetch_remote(kid)[0]
            except Exception:
                continue
            if is_state_table(data):
                buckets.append({
                    "kind": "state", "keysetids": [kid],
                    "vendor": data.get("vendor") or vendor,
                    "frequency": data.get("frequency") or 38000,
                    "power": None, "power_timings": None,
                    "preloaded": [],
                })
                continue
            keys = data.get("keys") or {}
            pkey = _find_key(list(keys.keys()), power_aliases)
            if not pkey:
                continue
            try:
                pt = miir.decrypt_pattern(keys[pkey], data.get("secret_key"))
            except Exception:
                continue
            cand = {
                "kid": kid, "vendor": data.get("vendor") or vendor,
                "freq": data.get("frequency") or g.get("frequency") or 38000,
                "keys": keys, "secret_key": data.get("secret_key"),
                "timings": {pkey: pt}, "power_key": pkey,
            }
            placed = False
            for b in buckets:
                if b.get("power_timings") and irlearn.same_code(b["power_timings"], pt, tol=0.22):
                    b["keysetids"].append(kid)
                    b["preloaded"].append(cand)
                    placed = True
                    break
            if not placed:
                buckets.append({
                    "kind": "pulse", "keysetids": [kid],
                    "vendor": cand["vendor"], "frequency": cand["freq"],
                    "power": None, "power_timings": pt, "power_key": pkey,
                    "preloaded": [cand],
                })
        return buckets

    def _wizard_prep_done(self, buckets):
        st = getattr(self, "autotest", None)
        if st is None or self.screen != "autotest":
            return
        if not buckets:
            self.autotest = None
            self.items = self._group_items()
            self.go("groups")
            self.toast_show("未能提取电源码，请手动选方案", DIM, 2.2)
            return
        st["groups"] = buckets
        st["i"] = 0
        st["sent"] = 0
        st["stage"] = "power"
        self.dirty = True

    def _wizard_emit_current(self):
        """后台只负责发射，主循环收到本轮完成事件后再解锁反馈。"""
        st = getattr(self, "autotest", None)
        if st is None or st.get("firing"):
            return
        stage = st.get("stage")
        if stage == "power":
            if st["i"] >= len(st["groups"]):
                return
            group = st["groups"][st["i"]]
        elif stage == "refine":
            if st["bucket_idx"] >= len(st["buckets"]):
                return
            bucket = st["buckets"][st["bucket_idx"]]
        elif stage == "verify":
            cand = st["candidates"][st["i"]]
            key = st["cur_key"]
        else:
            return

        def worker():
            if stage == "refine":
                freq, timings = bucket["freq"], bucket["timings"]
            elif stage == "verify":
                freq = cand.get("freq") or 38000
                timings = (cand.get("timings") or {}).get(key)
                if not timings:
                    timings = miir.decrypt_pattern(cand["keys"][key], cand.get("secret_key"))
            elif group.get("kind") == "state":
                kid = group["keysetids"][0]
                vendor = group.get("vendor")
                data = miir.remote(kid, vendor) if vendor else self._fetch_remote(kid)[0]
                cfg = kkac.AcConfig(data["keys"], kid)
                ac_st = cfg.initial_state()
                ac_st["power"] = st["ac_toggle"]
                timings = cfg.encode(ac_st, 1)
                freq = data.get("frequency") or group.get("frequency") or 38000
            else:
                timings = group.get("power_timings")
                if not timings and group.get("power"):
                    timings = miir.decrypt_pattern(group["power"])
                if not timings:
                    raise RuntimeError(tr("该方案没有电源码"))
                freq = group.get("frequency") or 38000
            with self.send_lock:
                if self.autotest is st:
                    miir.transmit(freq, timings)

        st["firing"] = True
        st["err"] = None
        self.dirty = True
        self.job.start("wizard_emit", "发射测试键", worker)

    def _wizard_emit_done(self, error):
        st = getattr(self, "autotest", None)
        if self.screen != "autotest" or not st or not st.get("firing"):
            return
        st["firing"] = False
        if error:
            st["sent"] = 0
            st["err"] = tr("发射失败 · 按 5 重试 ") + error[:24]
            return
        st["sent"] += 1
        if st["stage"] == "power" and st["groups"][st["i"]].get("kind") == "state":
            st["ac_toggle"] = 1 - st["ac_toggle"]

    @staticmethod
    def _wizard_can_answer(st):
        return not st.get("firing") and not st.get("err") and st.get("sent", 0) > 0

    def _wizard_snapshot(self, st):
        return {
            "stage": st["stage"],
            "i": st["i"],
            "matched_group": st["matched_group"],
            "candidates": list(st["candidates"]),
            "tested_keys": set(st["tested_keys"]),
            "cur_key": st["cur_key"],
            "buckets": list(st["buckets"]),
            "bucket_idx": st["bucket_idx"],
        }

    def _wizard_back_step(self):
        """4 键：退回上一步（支持从第 2 阶段精筛一路退回第 1 阶段电源组）。"""
        st = getattr(self, "autotest", None)
        if st is None:
            return
        hist = st.get("history") or []
        if hist:
            snap = hist.pop()
            st.update(snap)
            st["sent"] = 0
            st["err"] = None
            st["ac_toggle"] = 0
            self.dirty = True
            return
        if st.get("stage") == "power" and st["i"] > 0:
            st["i"] -= 1
            st["sent"] = 0
            st["err"] = None
            st["ac_toggle"] = 0
            self.dirty = True
        else:
            self.toast_show("已经是第 1 个了", DIM, 1.2)

    def _wizard_load_refine(self, group):
        """后台拉取同一电源家族下的候选码表（最多 12 套），动态挑出第 1 个区分键。"""
        preloaded = list(group.get("preloaded") or [])
        kids = list(group.get("keysetids") or [])[:12]
        cands = list(preloaded)
        loaded_ids = {c["kid"] for c in cands}
        for kid in kids:
            if kid in loaded_ids:
                continue
            try:
                data, vendor = self._fetch_remote(kid)
            except Exception:
                continue
            if is_state_table(data):
                continue
            cands.append({
                "kid": kid, "vendor": vendor,
                "freq": data.get("frequency") or group.get("frequency") or 38000,
                "keys": data.get("keys") or {},
                "secret_key": data.get("secret_key"),
                "timings": {},
            })
        cat = self._category_name()
        key_name, buckets = pick_distinguishing_key(cands, category=cat, tested_keys=())
        return {"group": group, "cands": cands, "key": key_name, "buckets": buckets}

    def _wizard_refine_done(self, res):
        st = getattr(self, "autotest", None)
        if st is None or self.screen != "autotest":
            return
        group = res["group"]
        cands = res.get("cands") or []
        key_name = res.get("key")
        buckets = res.get("buckets") or []
        if (not key_name or len(buckets) < 2 or len(cands) <= 1
                or len(cands) < len(group.get("keysetids") or [])):
            self._wizard_verify(cands, group)
            return
        st["stage"] = "refine"
        st["matched_group"] = group
        st["candidates"] = cands
        st["tested_keys"] = set()
        st["cur_key"] = key_name
        st["buckets"] = buckets
        st["bucket_idx"] = 0
        st["sent"] = 0
        st["err"] = None
        self.dirty = True

    def _wizard_verify(self, cands, group):
        """没有足够证据锁定唯一码表。常用键由用户逐套实测，明确确认才保存。"""
        self.match = None
        self._auto_save_next = False
        cands = [c for c in cands if filter_remote_keys(c.get("keys"))]
        if not cands:
            self.autotest = None
            self.fallback_sel = 0
            self.go("autotest_fallback")
            self.toast_show("没有可验证的码表，请重试或手动选择", DIM, 2.2)
            return
        self.autotest = {"stage": "verify", "candidates": cands, "matched_group": group,
                         "i": 0, "firing": False}
        self._wizard_verify_select(self.autotest, 0)
        self.go("autotest")

    def _wizard_verify_select(self, st, index):
        keys = filter_remote_keys(st["candidates"][index]["keys"])
        priority = WIZARD_VERIFY_KEYS.get(self._category_name(), WIZARD_DEFAULT_VERIFY_KEYS)
        keys.sort(key=lambda key: priority.index(key) if key in priority else len(priority))
        st.update(i=index, verify_keys=keys, cur_key=keys[0], sent=0, err=None)
        self.dirty = True

    def _wizard_finish_group(self, group):
        self.autotest = None
        self._auto_save_next = True
        self.open_pair(group, test=False)

    def _wizard_finish_candidate(self, cand, group=None):
        """锁定最终精筛出的唯一码表，自动保存到「我的遥控器」并打开遥控页。"""
        self.autotest = None
        self._auto_save_next = True
        target_group = {
            "kind": "pulse",
            "frequency": cand.get("freq") or 38000,
            "power": None,
            "keysetids": [cand["kid"]],
            "vendor": cand.get("vendor"),
        }
        if group and group.get("keysetids"):
            # 把命中的 kid 放到第 0 位，仍保留同组其他码表供 TAB 备用
            rest = [k for k in group["keysetids"] if k != cand["kid"]]
            target_group["keysetids"] = [cand["kid"]] + rest
        self.open_pair(target_group, test=False)

    def _wizard_advance_refine_key(self, st):
        """有且仅有一个命中时保存，否则继续区分或改为手动验证。"""
        cands = st["candidates"]
        if len(cands) == 1:
            self._wizard_finish_candidate(cands[0], st.get("matched_group"))
            return
        cat = self._category_name()
        key_name, buckets = pick_distinguishing_key(
            cands, category=cat, tested_keys=st["tested_keys"]
        )
        if not key_name or len(buckets) < 2:
            self._wizard_verify(cands, st.get("matched_group"))
            return
        st["cur_key"] = key_name
        st["buckets"] = buckets
        st["bucket_idx"] = 0
        st["sent"] = 0
        st["err"] = None
        self.dirty = True

    def _autotest_next(self, ok=False):
        """响应用户「6 有响应」(ok=True) 或「7 无响应」(ok=False)。"""
        st = getattr(self, "autotest", None)
        if st is None:
            return
        if not self._wizard_can_answer(st):
            if not st.get("firing"):
                self.toast_show("请先按 5 试发成功，再确认响应", DIM, 1.3)
            return
        stage = st.get("stage")
        if stage == "verify":
            if ok:
                self._wizard_finish_candidate(st["candidates"][st["i"]], st["matched_group"])
            elif st["i"] + 1 < len(st["candidates"]):
                self._wizard_verify_select(st, st["i"] + 1)
            else:
                self.autotest = None
                self.fallback_sel = 0
                self.go("autotest_fallback")
            return
        if stage == "power":
            groups = st["groups"]
            if st["i"] >= len(groups):
                self.autotest = None
                self.fallback_sel = 0
                self.go("autotest_fallback")
                return
            group = groups[st["i"]]
            if ok:
                kids = group.get("keysetids") or []
                if group.get("kind") == "state" or len(kids) <= 1:
                    self._wizard_finish_group(group)
                    return
                st["history"].append(self._wizard_snapshot(st))
                st["stage"] = "loading_refine"
                st["matched_group"] = group
                st["err"] = None
                self.dirty = True
                self.job.start("wizard_refine", "准备精筛验证键",
                               lambda: self._wizard_load_refine(group))
                return
            st["history"].append(self._wizard_snapshot(st))
            st["i"] += 1
            st["sent"] = 0
            st["err"] = None
            st["ac_toggle"] = 0
            if st["i"] >= len(groups):
                self.autotest = None
                self.fallback_sel = 0
                self.go("autotest_fallback")
                return
            self.dirty = True
        elif stage == "refine":
            buckets = st.get("buckets") or []
            bidx = st.get("bucket_idx", 0)
            if not buckets or bidx >= len(buckets):
                self._wizard_verify(st["candidates"], st.get("matched_group"))
                return
            st["history"].append(self._wizard_snapshot(st))
            if ok:
                st["candidates"] = list(buckets[bidx]["cands"])
                st["tested_keys"] = set(st["tested_keys"]) | {st["cur_key"]}
                self._wizard_advance_refine_key(st)
            else:
                if bidx + 1 < len(buckets):
                    st["bucket_idx"] = bidx + 1
                    st["sent"] = 0
                    st["err"] = None
                    self.dirty = True
                else:
                    # 本键所有波形桶都无响应（例如设备当前画面不响应 OK 键）：
                    # 不淘汰候选集，直接换下一个区分键，和手机逻辑一致。
                    st["tested_keys"] = set(st["tested_keys"]) | {st["cur_key"]}
                    self._wizard_advance_refine_key(st)

    def _autotest_fallback_key(self, name, value=1):
        if value == 2 and name not in ("4", "5", "UP", "DOWN", "F", "X", "W", "S"):
            return
        if name in ("ESC", "7"):
            self._auto_start_autotest = False
            self.items = self._brand_items()
            self.go("brands")
            return
        if name in ("4", "UP", "F", "W"):
            self.fallback_sel = max(0, self.fallback_sel - 1)
            self.dirty = True
            return
        if name in ("5", "DOWN", "X", "S"):
            self.fallback_sel = min(2, self.fallback_sel + 1)
            self.dirty = True
            return
        if name in ("6", "ENTER"):
            if self.fallback_sel == 0:
                if self.groups:
                    self.start_automatch()
                elif self.device:
                    self.start_category_automatch(self.device)
            elif self.fallback_sel == 1:
                dev_name = (self.device or {}).get("name") or "电视"
                self.start_learn(dev_name)
            else:
                self._auto_start_autotest = False
                self.items = self._group_items()
                self.go("groups")

    def _autotest_tick(self):
        """人控节奏，不再自动倒计时跳格。"""
        return

    def _autotest_key(self, name):
        st = getattr(self, "autotest", None)
        if st is None:
            self.open_home()
            return
        stage = st.get("stage")
        if name == "ESC":
            self.job.cancel()
            self.autotest = None
            self._auto_start_autotest = False
            self.items = self._brand_items() if self.brands else self._group_items()
            self.go("brands" if self.brands else "groups")
            return
        if stage in ("loading_power", "loading_refine"):
            if name == "8":
                self.job.cancel()
                self.autotest = None
                self.items = self._group_items()
                self.go("groups")
            return
        if name == "8":
            if stage == "refine" and st.get("candidates"):
                if st.get("firing"):
                    return
                self._wizard_verify(st["candidates"], st.get("matched_group"))
                return
            self.job.cancel()
            self.autotest = None
            self._auto_start_autotest = False
            self.items = self._brand_items() if self.brands else self._group_items()
            self.go("brands" if self.brands else "groups")
            return
        if st.get("firing"):
            return
        if stage == "verify" and name == "TAB":
            self._wizard_verify_select(st, (st["i"] + 1) % len(st["candidates"]))
        elif stage == "verify" and name == "4":
            keys = st["verify_keys"]
            key = keys[(keys.index(st["cur_key"]) + 1) % len(keys)]
            st.update(cur_key=key, sent=0, err=None)
            self.dirty = True
        elif name == "4":
            self._wizard_back_step()
        elif name in ("5", "ENTER", "SPACE"):
            self._wizard_emit_current()
        elif name == "6":
            self._autotest_next(ok=True)
        elif name == "7":
            self._autotest_next(ok=False)

    def _clear_remote_view(self):
        # 新设备载入失败也不能保留上一台的键位、补录目标或空调状态。
        self.model = self.footer_slots = self.ac = self.ac_state = None
        self.ir_keys, self.remote_keys_all = [], []
        self.grid_sel = 0

    def open_pair(self, group, test=True):
        """选中方案：先试发该组电源码，再载入组内第一个码表。"""
        self.learned_remote = None
        self._learned_keys = {}
        self._remote_origin = "groups"
        self._clear_remote_view()
        if self.device:
            self.category = self.device.get("name")
        if group.get("kind") == "state":
            # 状态型空调：按当前状态拼整帧，走 kkac 编码器
            self.ac = None
            self.group = group
            self.keyset_pos = 0
            self.items = []
            self.go("remote")
            kid = group["keysetids"][0]
            vendor = group.get("vendor")
            self.job.start("ac", "读取空调码表", lambda: self._load_ac(kid, vendor))
            return
        self.ac = None
        self.group = group
        self.keyset_pos = 0
        self.items = []
        self.go("remote")
        label = "试发电源码" if test else "载入码表"
        self.job.start("pair", label, lambda: self._pair(group, 0, test=test))

    def swap_keyset(self):
        if getattr(self, "_auto_save_next", False):
            self.toast_show("正在载入已确认的码表，请稍候", DIM, 1.3)
            return
        if getattr(self, "learned_remote", None) or (
                self.group and self.group.get("kind") == "learned"):
            self.toast_show("自学遥控器没有备用码表", DIM, 1.4)
            return
        if not self.group:
            self.toast_show("该记录没有方案信息", DIM, 1.4)
            return
        kids = self.group["keysetids"]
        if len(kids) < 2:
            self.toast_show("本方案只有 1 个码表", DIM, 1.4)
            return
        pos = (self.keyset_pos + 1) % len(kids)
        self.keyset_pos = pos
        self.job.start("swap", "换下一个码表", lambda: self._pair(self.group, pos, test=False))

    def _load_ac(self, kid, vendor):
        """状态型码表：确认 1002 模板存在，建立可编码的配置对象。"""
        data = miir.remote(kid, vendor) if vendor else self._fetch_remote(kid)[0]
        if not is_state_table(data):
            # 预标记与实际不符（例如空调品牌里混着的 type=1 普通码表）：
            # 按普通码表走，不要硬塞进拼帧器。
            return self._pulse_result(data, kid, data.get("vendor") or vendor)
        return {"ac": True, "remote": data,
                "cfg": kkac.AcConfig(data["keys"], kid),
                "freq": data.get("frequency") or 38000,
                "vendor": data.get("vendor") or vendor,
                "kid": kid}

    @staticmethod
    def _pulse_result(data, kid, vendor, group=None, pos=0, total=1,
                      tested=False, error=None):
        names = list((data.get("keys") or {}).keys())
        if not names:
            raise RuntimeError(tr("该码表没有按键"))
        return {"ac": False, "names": names, "remote": data,
                "freq": data.get("frequency") or (group or {}).get("frequency") or 38000,
                "vendor": vendor, "kid": kid, "pos": pos, "total": total,
                "tested": tested, "error": error}

    @staticmethod
    def _fetch_remote(kid):
        last = None
        vendors = [miir._guess_vendor(kid), "mi", "kk", "mx", "yk"]
        seen = []
        for vendor in vendors:
            if vendor in seen:
                continue
            seen.append(vendor)
            try:
                data = miir.remote(kid, vendor)
                if data.get("keys"):
                    return data, vendor
            except Exception as exc:  # noqa: BLE001
                last = exc
        raise RuntimeError(tr("取不到码表 %s: %s") % (kid, last))

    def _pair(self, group, pos, test=True):
        kids = group["keysetids"]
        kid = kids[min(pos, len(kids) - 1)]
        tested = False
        error = None
        if test and group.get("power"):
            try:
                timings = miir.decrypt_pattern(group["power"])
                with self.send_lock:
                    miir.transmit(group["frequency"], timings)
                tested = True
            except Exception as exc:  # noqa: BLE001
                error = tr("试发失败: %s") % str(exc)[:40]
        data, vendor = self._fetch_remote(kid)
        if is_state_table(data):
            # 分组树里也可能混着状态型码表，按码表内容而非预标记分流
            return {"ac": True, "remote": data, "cfg": kkac.AcConfig(data["keys"], kid),
                    "freq": data.get("frequency") or group["frequency"],
                    "vendor": vendor, "kid": kid}
        return self._pulse_result(data, kid, vendor, group, pos, len(kids),
                                  tested, error)

    # ---------------------------------------------------------- 按键

    def _allows_repeat(self, name):
        if self.screen == "remote":
            if name in CURSOR_MOVES:
                return True
            if name in BOTTOM_KEYS and not self.ac and not getattr(self, "sending", 0):
                label, target = self._remote_footer()[BOTTOM_KEYS.index(name)]
                return bool(target and label in ("音量+", "音量-"))
            return False
        if self.screen in ("brands", "types"):
            return name in ("4", "5", "UP", "DOWN")
        if self.screen == "home":
            return name in CURSOR_MOVES
        if self.screen in ("groups", "learntypes", "mylearned", "import", "save_confirm",
                           "autotest_fallback", "match_next", "flipper"):
            return name in CURSOR_MOVES or name in ("4", "5")
        return False

    def on_key(self, code, value):
        name = KEYS.get(code)
        if name is None:
            return
        if value == 1:
            self._pressed = (name, self.screen)
            self.hold_key, self.hold_n = None, 0
        elif value == 0:
            if getattr(self, "_pressed", None) and self._pressed[0] == name:
                self._pressed = None
                self.hold_key, self.hold_n = None, 0
            return
        elif (value != 2 or getattr(self, "_pressed", None) != (name, self.screen)
              or not self._allows_repeat(name)):
            return
        if self.screen == "remote":
            job = getattr(self, "job", None)
            if job and (job.running or job.done):
                # 完成与主循环应用结果之间仍显示加载页，只接受返回。
                if name in ("ESC", "7"):
                    self._back()
                return
            if not self.ir_keys and name == "7":
                self._back()
                return
        if self.screen == "save_confirm":
            self._save_confirm_key(name, value)
            return
        if self.screen == "rename_item":
            self._rename_key(name, value)
            return
        if self.screen == "home":
            self._key_home(name, value)
            return
        if self.screen == "autotest":
            self._autotest_key(name)
            return
        if self.screen == "autotest_fallback":
            self._autotest_fallback_key(name, value)
            return
        if self.screen == "match":
            self._match_key(name)
            return
        if self.screen == "match_next":
            self._match_next_key(name, value)
            return
        if self.screen == "flipper":
            self._flip_key(name, value)
            return
        if self.screen == "learn":
            self._learn_key(name)
            return
        if self.screen == "quick_learn":
            self._qlearn_key(name, value)
            return
        # 屏幕下方的 4~8 五颗键固定对应底栏 slot；
        # 必须先拦截，否则遥控屏会被码表里的数字键名抢走。
        if name == "8" and self.screen == "mylearned":
            if value != 2:
                self._delete_my_remote()
            return
        if name == "7" and self.screen == "mylearned":
            if value != 2:
                self._open_rename_item()
            return
        if self.screen == "mylearned" and name in ("TAB", "Z", "C", "LEFT", "RIGHT"):
            if value != 2:
                self._my_switch_tab(-1 if name in ("Z", "LEFT") else 1)
            return
        if name in BOTTOM_KEYS:
            self._footer_key(name, value)
            return
        # 品牌页与类目页免 TAB 直接按首字母/简拼即时筛选：26 个字母键与退格直通筛选，4/5 上下选，6/Enter 进入
        if self.screen == "brands":
            self._key_brands(name, value)
            return
        if self.screen == "types":
            self._key_types(name, value)
            return
        # 直接红外键：Y/U/I/H/J/K/V/B/N 与 3×3 九宫格物理键位一一对应。
        # - 导航型（电视/盒子/机顶盒/投影仪等）：固定发方向/确定/返回/自定义；
        # - 功能面板型（风扇/灯泡/净化器/热水器/单反/电饭煲等）：直接发当前页对应格；
        # - 状态型空调：直接发对应空调控制格。
        # 与 F/X/Z/C + Enter 的光标路径完全分开；长按重复不连发。
        if self.screen == "remote" and name in GRID_SLOT_KEYS:
            if value != 2:
                self._remote_shortcut(name)
            return
        if self.screen == "remote":
            self._key_remote(name)
        else:
            self._key_list(name)

    def _footer_key(self, name, value):
        """底栏 4~8：列表屏=上/下/选定/返回，遥控屏=5 个快捷发射。"""
        slot = BOTTOM_KEYS.index(name)
        repeat = value == 2  # 内核长按重复，只让上/下连动
        if self.screen == "remote":
            self._footer_action(slot)  # on_key 已过滤长按，只允许实际音量键重复
            return
        if slot in (0, 1):
            step = self._hold_step(name) * (-1 if slot == 0 else 1)
            last = max(0, len(self.items) - 1)
            self.sel = max(0, min(last, self.sel + step))
            self._clamp_view()
            self.dirty = True
        elif slot == 2:
            if not repeat:
                self._activate()
        elif slot == 3:
            if not repeat:
                self._back()
        elif slot == 4:
            # 键 8：品牌页=清空筛选，方案页=删除自学方案，学习页=导入
            if not repeat and self.screen == "learntypes":
                self.open_import()
                return
            if not repeat and self.screen == "groups":
                self._delete_learned()
                return
            if not repeat and self.screen == "brands":
                if self.query:
                    self.query = ""
                    self.searching = False
                    self._refresh_brands()
                    self.toast_show("已清空筛选", DIM, 1.2)
                else:
                    self.toast_show("直接按首字母即可筛选（如 hx/t）", DIM, 1.6)
            if not repeat and self.screen == "types":
                if self.type_query:
                    self.type_query = ""
                    self._build_items()
                    self.sel = 0
                    self.view = 0
                    self.dirty = True
                    self.toast_show("已清空搜索", DIM, 1.2)
                else:
                    self.toast_show("直接打字可搜类目或热门品牌（如 tcl/kt）", DIM, 1.6)

    # ---------------------------------------------------------- 品牌搜索

    def _search_stop(self):
        self.searching = False
        self.query = ""
        self._refresh_brands()

    def _refresh_brands(self):
        self.items = self._brand_items()
        self.sel = 0
        self.view = 0
        self.dirty = True

    def _key_brands(self, name, value):
        """品牌页免模式切换：字母/数字直接简拼筛选，方向上下导航，退格删字，ESC 有词先清空。"""
        if name in ("UP", "DOWN"):
            step = self._hold_step(name) * (-1 if name == "UP" else 1)
            last = max(0, len(self.items) - 1)
            self.sel = max(0, min(last, self.sel + step))
            self._clamp_view()
            self.dirty = True
            return
        if value == 2:
            return                       # 长按重复只用于上下，不重复输入字母
        if name == "ESC":
            if self.query or self.searching:
                self._search_stop()
            else:
                self._back()
        elif name == "TAB":
            if self.query:
                self._search_stop()
        elif name == "ENTER":
            self._activate()
        elif name == "BACKSPACE":
            if self.query:
                self.query = self.query[:-1]
                self.searching = bool(self.query)
                self._refresh_brands()
        elif len(name) == 1 and name.isalnum() and len(self.query) < SEARCH_MAX:
            if not self.brands:
                self.toast_show("品牌还没读完", DIM, 1.2)
                return
            self.query += name.lower()
            self.searching = True
            self._refresh_brands()

    def _hold_step(self, name):
        if name == self.hold_key:
            self.hold_n += 1
        else:
            self.hold_key, self.hold_n = name, 0
        if self.hold_n < 8:
            return 1
        if self.hold_n < 22:
            return 3
        return 8

    def _key_list(self, name):
        if self.screen == "mylearned" and name == "R" and self._cur_learned():
            self._resume_learn(self._cur_learned())
            return
        # 这块键盘没有方向键键码（设备树 keymap 46 项里没有 103/105/106/108），
        # 方向操作就是 F/X 上下、Z/C 翻页；W/A/S/D 与方向键只是兼容别名，不对外宣传。
        moves = {"UP": -1, "F": -1, "W": -1, "DOWN": 1, "X": 1, "S": 1}
        pages = {"Z": -6, "LEFT": -6, "A": -6, "C": 6, "RIGHT": 6, "D": 6}
        if name in moves:
            step = self._hold_step(name) * moves[name]
            self.sel = max(0, min(len(self.items) - 1, self.sel + step))
            self._clamp_view()
            self.dirty = True
        elif name in pages:
            self.sel = max(0, min(len(self.items) - 1, self.sel + pages[name]))
            self._clamp_view()
            self.dirty = True
        elif name == "ENTER":
            self._activate()
        elif name == "ESC":
            self._back()
        else:
            self.hold_key, self.hold_n = None, 0

    def _key_remote(self, name):
        # 光标路径：F/X/Z/C（兼保留 WASD/真实方向键）移动，Enter 执行当前格。
        # U/B/H/K/J 已在 on_key 作为直接红外键拦截，绝不在这里重复处理。
        if name in CURSOR_MOVES:
            self._grid_move(CURSOR_MOVES[name])
        elif name == "ENTER":
            self._press_cell(self.grid_sel)
        elif name == "ESC":
            self._back()
        elif name == "TAB":
            self.swap_keyset()
        elif name == "R" and not self.ac and not self.job.running:
            if self.learned_remote:
                self._resume_learn(self.learned_remote)
            elif self.model and self.remote_keys_all:
                rem = {"kind": "saved", "id": self.model["id"],
                       "label": self.model.get("name") or self.model["id"]}
                self.qlearn = {"direct": True, "remotes": [rem], "rem_sel": 0}
                if self._override_choices(self.remote_keys_all, self._remote_footer(), self.ir_keys):
                    self.go("quick_learn")
                else:
                    self.qlearn = None
        elif name == "SPACE":
            if "ok" in self.remote_keys_all:
                self.send_ir("ok")
            elif "确定" in self.remote_keys_all:
                self.send_ir("确定")
        elif name == "BACKSPACE":
            if "back" in self.remote_keys_all:
                self.send_ir("back")
            elif "返回" in self.remote_keys_all:
                self.send_ir("返回")
        elif len(name) == 1 and name.isdigit():
            if self.ac:
                return                 # 状态型遥控没有数字键
            # 4~8 已在 on_key 归底栏，这里只剩 1/2/3/9/0 直接发数字码
            if name in self.remote_keys_all:
                self.send_ir(name)
            else:
                self.toast_show(tr("该码表没有 %s 键") % name, DIM, 1.2)

    def _category_name(self):
        if getattr(self, "learned_remote", None):
            return getattr(self, "category", None)
        dev = getattr(self, "device", None)
        if isinstance(dev, dict) and dev.get("name"):
            return dev.get("name")
        return getattr(self, "category", None)

    def _layout_mode(self):
        if self.ac:
            return "ac"
        mode = getattr(self, "layout_mode", None)
        if mode in ("dpad", "panel"):
            return mode
        return resolve_layout_mode(self._category_name(), self.remote_keys_all)

    def _remote_footer(self):
        slots = getattr(self, "footer_slots", None)
        if slots is not None:
            return slots
        return resolve_footer(self._category_name(), self.remote_keys_all)

    def _remote_shortcut(self, key):
        """Y/U/I/H/J/K/V/B/N 直接发红外，与网格光标互不干扰。"""
        slot = GRID_SLOT_KEYS.index(key)
        if self.ac:
            if slot < len(self.ir_keys) and self.ir_keys[slot] is not None:
                self._ac_press(self.ir_keys[slot])
            return
        if self._layout_mode() == "panel":
            page = self.grid_sel // GRID_PER_PAGE
            idx = page * GRID_PER_PAGE + slot
            if idx < len(self.ir_keys) and self.ir_keys[idx] is not None:
                self._press_cell(idx)
            return
        label, aliases = REMOTE_SHORTCUTS[key]
        target = _find_key(self.remote_keys_all, aliases)
        if target is not None:
            self.send_ir(target)
        else:
            self.toast_show(tr("该遥控器没有「%s」") % label, DIM, 1.3)

    def _footer_action(self, slot):
        if self.ac:
            self._ac_press(AC_FOOTER_ACTIONS[slot])
            return
        # 底栏按当前设备类目与完整码表动态解析，避免风扇/灯泡/热水器等强套电视音量/静音键。
        label, target = self._remote_footer()[slot]
        if target:
            self.send_ir(target)
        elif label:
            self.toast_show(tr("该码表没有「%s」") % label, DIM, 1.3)

    def _press_cell(self, idx):
        """Enter 或面板直发键执行指定格。"""
        if idx < 0 or idx >= len(self.ir_keys):
            return
        name = self.ir_keys[idx]
        if name is None:
            return
        if not self.ac and name not in self.remote_keys_all:
            self.toast_show(tr("该遥控器没有「%s」") % ir_label(name), DIM, 1.3)
            return
        if self.ac:
            self._ac_press(name)          # 状态型：先改完整状态再拼帧
        else:
            self.send_ir(name)

    def _grid_move(self, delta):
        """按真实方向移动，跳过空白格；只在跨页时允许越过行首/行尾。"""
        total = len(self.ir_keys)
        if total <= 0:
            return
        if self.grid_sel >= total or self.ir_keys[self.grid_sel] is None:
            self.grid_sel = default_grid_selection(self.ir_keys)
            self.dirty = True
            return
        target = self.grid_sel
        for _ in range(total):
            nxt = target + delta
            if nxt < 0 or nxt >= total:
                break
            if delta in (1, -1):
                col = target % GRID_COLS
                same_page = target // GRID_PER_PAGE == nxt // GRID_PER_PAGE
                if same_page and ((delta < 0 and col == 0)
                                  or (delta > 0 and col == GRID_COLS - 1)):
                    break
            if self.ir_keys[nxt] is not None:
                self.grid_sel = nxt
                self.dirty = True
                return
            target = nxt

    def _clamp_view(self):
        rows = 5 if self.screen in ("mylearned", "types") else 6
        if self.sel < self.view:
            self.view = self.sel
        elif self.sel >= self.view + rows:
            self.view = self.sel - rows + 1
        self.view = max(0, min(self.view, max(0, len(self.items) - rows)))

    def _back(self):
        if self.screen == "brands" and (self.query or self.searching):
            # 有筛选词时「返回」先清空筛选，再按一次才离开品牌页
            self._search_stop()
        elif self.screen == "types" and getattr(self, "type_query", ""):
            self.type_query = ""
            self._build_items()
            self.sel = 0
            self.view = 0
            self.dirty = True
        elif self.screen == "remote":
            if getattr(self, "_auto_save_next", False) or self.job.running or self.job.done:
                self.job.cancel()
                self._auto_save_next = False
            origin = getattr(self, "_remote_origin", None)
            was_learned = bool(
                getattr(self, "learned_remote", None)
                or (self.group and self.group.get("kind") == "learned")
            )
            self.learned_remote = None
            self._learned_keys = {}
            if origin == "mylearned" or (was_learned and not self.brand and not self.groups):
                self.group = None
                self.open_my_learned()
            elif self.group:
                self.items = self._group_items()
                self.go("groups")
            else:
                self.open_home()
        elif self.screen == "import":
            self._import_back()
        elif self.screen in ("mylearned", "learntypes", "types"):
            self.open_home()
        elif self.screen == "groups":
            self._auto_start_autotest = False
            self.items = self._brand_items()
            self.go("brands")
        elif self.screen == "brands":
            if getattr(self, "_match_pick_brand", False):
                self._match_pick_brand = False
                self.go("match_next")
                return
            self._build_items()
            self.go("types")
        else:
            self.running = False

    def _activate(self):
        if not self.items:
            return
        item = self.items[self.sel]
        kind = item.get("kind")
        if kind == "learntypes":
            self.open_learn_types()
        elif kind == "mylearned":
            self.open_my_learned()
        elif kind == "learntype":
            self.start_learn(item.get("label") or "")
        elif kind == "quick_learn":
            self.start_quick_learn()
        elif kind == "flipper_match":
            self.open_flipper_match()
        elif kind == "import_dir":
            self._import_open_dir(item["data"])
        elif kind == "import_file":
            self._import_file(item["data"])
        elif kind == "learned":
            self.open_learned(item["data"])
        elif kind == "single":
            self._send_single(item["data"])
        elif kind == "device":
            if self.flow == "automatch":
                self.start_category_automatch(item["data"])
            else:
                self.open_brands(item["data"])
        elif kind == "quick_brand":
            dev = item["data"]["device"]
            bname = item["data"]["brand_name"]
            if self.flow == "automatch":
                self.start_category_automatch(dev)
            else:
                self._quick_brand_target = bname
                self.open_brands(dev)
        elif kind == "brand":
            if getattr(self, "_match_pick_brand", False):
                self._match_pick_brand = False
                self._match_compare_brand(item["data"])
            else:
                self.open_groups(item["data"])
        elif kind == "auto":
            self.start_autotest()
        elif kind == "automatch":
            self.start_automatch()
        elif kind == "group":
            self.open_pair(item["data"])
        elif kind == "saved_model":
            self.learned_remote = None
            self._learned_keys = {}
            self._remote_origin = "mylearned"
            self._auto_save_next = False
            self.device = None
            self.category = item["data"].get("category")
            self._clear_remote_view()
            self.group = None
            self.model = dict(item["data"])
            self.items = []
            self.go("remote")
            kid, vendor = self.model["id"], self.model.get("vendor")
            self.ac = None
            self.job.start("swap", "载入码表", lambda: self._direct(kid, vendor))

    def _direct(self, kid, vendor):
        # v1.0.0 收藏首次打开时先迁移本地旧缓存，不等待联网超时。
        data = miir.cached_remote(kid, vendor)
        used = data.get("vendor") if data else None
        if not data and vendor:
            try:
                data = miir.remote(kid, vendor)
                used = vendor
            except Exception:  # noqa: BLE001
                data = None
        if not data or not data.get("keys"):
            data, used = self._fetch_remote(kid)
        try:
            miir.pin_remote(kid, used, data)
        except (OSError, ValueError, TypeError):
            self.toast_show("离线副本写入失败 · 本次仍可使用", DANGER, 3.0)
        if is_state_table(data):
            return {"ac": True, "cfg": kkac.AcConfig(data["keys"], kid),
                    "freq": data.get("frequency") or 38000, "vendor": used, "kid": kid}
        return self._pulse_result(data, kid, used)

    # ---------------------------------------------------------- 任务结果

    def poll_job(self):
        taken = self.job.take()
        if taken is None:
            return
        kind, result, error = taken
        self.dirty = True
        # 学习任务必须抢在通用错误分支前面：否则出错时只弹一行英文原文，
        # 而且录码会话不会再被支起来（按第二下就没反应，之前就是这么坏的）。
        if kind == "learn":
            self._learn_done(result, error)
            return
        if kind == "qlearn":
            self._qlearn_done(result, error)
            return
        if kind in ("flip_listen", "flip_install"):
            self._flip_done(kind, result, error)
            return
        if kind == "wizard_emit":
            self._wizard_emit_done(error)
            return
        if error:
            if kind in ("pair", "ac"):
                self._auto_save_next = False
            self.error = error
            self.toast_show(error[:60] if i18n.is_english() else error[:40], DANGER, 4.0)
            return
        self.error = None
        if kind == "match":
            self._match_done(result)
        elif kind == "match_refine_load" and isinstance(result, dict):
            self._match_refine_loaded(result)
        elif kind == "match_refine_listen" and isinstance(result, dict):
            self._match_refine_heard(result)
        elif kind == "wizard_prep" and isinstance(result, list):
            self._wizard_prep_done(result)
        elif kind == "wizard_refine" and isinstance(result, dict):
            self._wizard_refine_done(result)
        elif kind == "devices" and isinstance(result, list):
            self.devices = result
            if self.screen == "types":
                self._build_items()
        elif kind == "brands" and isinstance(result, list):
            self.brands = result
            self.items = self._brand_items()
            target = getattr(self, "_quick_brand_target", None)
            if target and self.screen == "brands":
                self._quick_brand_target = None
                hit = None
                for b in self.brands:
                    bn = str(b.get("name") or "")
                    if bn == target or bn.startswith(target):
                        hit = b
                        break
                if hit is not None:
                    self.open_groups(hit)
                else:
                    self.query = target.lower()[:SEARCH_MAX]
                    self.searching = True
                    self._refresh_brands()
        elif kind == "tree" and isinstance(result, dict):
            self.groups = result.get("groups") or []
            self.items = self._group_items()
            if getattr(self, "_auto_start_autotest", False) and self.screen == "groups":
                self._auto_start_autotest = False
                if self.groups:
                    self.start_autotest()
                else:
                    self.toast_show("该品牌暂无可用方案", DIM, 2.2)
        elif kind == "ac" and isinstance(result, dict):
            if result.get("ac") is False:
                self._apply_table(result)
            else:
                self._install_ac(result)
        elif kind in ("pair", "swap") and isinstance(result, dict):
            if result.get("ac"):
                self._install_ac(result)
                return
            self._apply_table(result)
            if kind == "pair":
                if result.get("error"):
                    self.toast_show(result["error"], DANGER, 3.0)
                elif result.get("tested"):
                    self.toast_show("已试发电源码 · 没反应就 ESC 换下一方案", ACCENT, 2.6)

    def _apply_table(self, result):
        self.learned_remote = None
        self._learned_keys = {}
        self.ac = None
        cat = self._category_name()
        self.category = cat
        names = filter_remote_keys(result["names"])
        self.remote_keys_all = list(names)
        self.layout_mode, self.footer_slots, self.ir_keys = prepare_remote_view(
            names, category=cat
        )
        self.freq = result["freq"]
        self.grid_sel = default_grid_selection(self.ir_keys, mode=self.layout_mode)
        self.keyset_pos = result.get("pos", 0)
        kid = result.get("kid")
        brand_name = self.brand["name"] if self.brand else ""
        label = "%s 方案 %d" % (brand_name, self._group_number()) if self.group else kid
        self.model = {"id": kid, "name": label, "vendor": result.get("vendor")}
        if getattr(self, "_auto_save_next", False):
            self._auto_save_next = False
            fav_label = ("%s %s" % (brand_name, cat or "")).strip() or label
            short_id = self._short_mid(kid)
            sub_txt = "%s · %d键" % (short_id, len(names)) if short_id else ("%d 键" % len(names))
            self._request_save_favorite({
                "mid": kid, "label": fav_label, "vendor": result.get("vendor"),
                "_remote": result.get("remote"),
                "brand": brand_name, "category": cat, "keys": len(names),
                "sub": sub_txt,
            })

    def _install_ac(self, result):
        """把状态型码表装进遥控页（网格是功能按钮，不是码库数字键）。"""
        self.learned_remote = None
        self._learned_keys = {}
        self.category = self._category_name() or "空调"
        self.layout_mode = "ac"
        self.footer_slots = None
        self.ac = result["cfg"]
        self.ac_state = self.ac.initial_state()
        self._ac_request = None
        self._ac_status = "目标"
        self.freq = result["freq"]
        self.grid_sel = 0
        self.remote_keys_all = list(AC_GRID)
        self.ir_keys = list(AC_GRID)
        brand_name = self.brand["name"] if self.brand else ""
        label = "%s 状态型" % brand_name if brand_name else result["kid"]
        self.model = {"id": result["kid"], "name": label,
                      "vendor": result.get("vendor")}
        if getattr(self, "_auto_save_next", False):
            self._auto_save_next = False
            fav_label = ("%s %s" % (brand_name, self.category)).strip() or label
            short_id = self._short_mid(result["kid"])
            self._request_save_favorite({
                "mid": result["kid"], "label": fav_label, "_remote": result.get("remote"),
                "vendor": result.get("vendor"), "brand": brand_name,
                "kind": "state", "category": self.category,
                "sub": ("%s · 空调" % short_id) if short_id else "状态型",
            })

    def _group_number(self):
        if not self.group:
            return 0
        try:
            return self.groups.index(self.group) + 1
        except ValueError:
            return 0

    # ---------------------------------------------------------- 绘制

    def draw(self):
        image = Image.new("RGB", (W, H), BG)
        d = localized_draw(image)
        if self.sel >= len(self.items):
            self.sel = max(0, len(self.items) - 1)
        if self.screen == "home":
            self._draw_home(d)
        elif self.screen == "save_confirm":
            self._draw_save_confirm(d)
        elif self.screen == "rename_item":
            self._draw_rename_item(d)
        elif self.screen == "remote":
            self._draw_remote(d)
        elif self.screen == "autotest":
            self._draw_autotest(d)
        elif self.screen == "autotest_fallback":
            self._draw_autotest_fallback(d)
        elif self.screen == "learn":
            self._draw_learn(d)
        elif self.screen == "quick_learn":
            self._draw_qlearn(d)
        elif self.screen == "match":
            self._draw_match(d)
        elif self.screen == "match_next":
            self._draw_match_next(d)
        elif self.screen == "flipper":
            self._draw_flipper(d)
        else:
            self._draw_list(d)
        self.last_frame = image
        if self.fb is not None:
            self.fb.show(image)

    @staticmethod
    def _draw_icon(d, kind, cx, cy, color):
        """纯矢量小图标（12x12），零字体缺字风险。"""
        if kind == "star":
            d.rounded_rectangle((cx - 4, cy - 6, cx + 4, cy + 6), radius=2, outline=color, width=1)
            d.rectangle((cx - 1, cy - 4, cx + 1, cy - 3), fill=color)
            d.line((cx - 2, cy, cx + 2, cy), fill=color, width=1)
            d.line((cx - 2, cy + 3, cx + 2, cy + 3), fill=color, width=1)
        elif kind == "bolt":
            pts = [(cx + 1, cy - 6), (cx - 4, cy + 1), (cx, cy + 1),
                   (cx - 1, cy + 6), (cx + 4, cy - 1), (cx, cy - 1)]
            d.polygon(pts, fill=color)
        elif kind == "wave":
            d.ellipse((cx - 2, cy + 1, cx + 2, cy + 5), fill=color)
            d.arc((cx - 5, cy - 2, cx + 5, cy + 8), 215, 325, fill=color, width=1)
            d.arc((cx - 8, cy - 5, cx + 8, cy + 11), 215, 325, fill=color, width=1)
        elif kind == "rec":
            d.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), outline=color, width=1)
            d.ellipse((cx - 2, cy - 2, cx + 2, cy + 2), fill=color)

    def _draw_home(self, d):
        count = self._saved_count()
        dev_n = len(self.devices) or 13
        right = (tr("已存 %d 个 · %d 类") % (count, dev_n)) if count else (tr("%d 类码库") % dev_n)
        self._header(d, "IR Master · 红外大师  v1.0.1", right)

        cards = [
            ("我的遥控器", (tr("%d 个 · 拿来就用") % count) if count else "还没有 · 先配一个", "star", "4"),
            ("智能配对", "无遥控器 · 逐键精筛", "bolt", "5"),
            ("按键识码", "有遥控器 · 找全套", "wave", "6"),
            ("红外学习", "录单键 / 录整套", "rec", "7"),
        ]
        cw, ch = 148, 46
        gx, gy = 8, 6
        x0 = (W - (2 * cw + gx)) // 2
        y0 = 25
        sel_idx = max(0, min(3, getattr(self, "home_sel", 0)))

        for idx, (title, sub, icon, key_badge) in enumerate(cards):
            col, row = idx % 2, idx // 2
            x = x0 + col * (cw + gx)
            y = y0 + row * (ch + gy)
            sel = (idx == sel_idx)
            d.rounded_rectangle((x, y, x + cw, y + ch), radius=6,
                                fill=ACCENT if sel else CARD,
                                outline=ACCENT if sel else CARD_BORDER)
            ic_bg = SEL_TXT if sel else "#1e2e3b"
            ic_fg = ACCENT if sel else ACCENT_TXT
            d.rounded_rectangle((x + 7, y + 10, x + 29, y + 34), radius=5, fill=ic_bg)
            self._draw_icon(d, icon, x + 18, y + 22, ic_fg)

            b_bg = "#c85527" if sel else "#1c2a36"
            b_fg = SEL_TXT if sel else DIM
            d.rounded_rectangle((x + cw - 17, y + 5, x + cw - 5, y + 17), radius=3, fill=b_bg)
            d.text((x + cw - 11, y + 11), key_badge, font=font(8, True), fill=b_fg, anchor="mm")

            t_col = SEL_TXT if sel else FG
            s_col = "#4a2510" if sel else DIM
            d.text((x + 35, y + 15), title, font=font(12, True), fill=t_col, anchor="lm")
            d.text((x + 35, y + 33), clip(font(9), sub, cw - 40), font=font(9), fill=s_col, anchor="lm")

        if not self._toast_active():
            d.text((8, 130), "FXZC 切换 · Enter 进入 · L 语言", font=font(9), fill=DIM, anchor="lm")
        self._footer(d, ["我的", "配对", "识码", "学习", "选类目"], active_slot=sel_idx)
        self._toast_bar(d)

    def _header(self, d, title, right="", title_color=FG):
        d.rectangle((0, 0, W, 19), fill=PANEL)
        face = fit_font(13, True, title, 208, 10)
        d.text((7, 10), clip(face, title, 208), font=face,
               fill=title_color, anchor="lm")
        if right:
            face = fit_font(10, False, right, 92)
            d.text((W - 7, 10), clip(face, right, 92), font=face,
                   fill=DIM, anchor="rm")
        d.line((0, 19, W, 19), fill="#1d2a35")

    def _footer(self, d, labels, active_slot=None):
        d.rectangle((0, 136, W, H), fill=PANEL)
        d.line((0, 136, W, 136), fill="#1d2a35")
        for slot, text in enumerate(labels[:5]):
            if not text:
                continue
            cx = BOTTOM_X[slot]
            is_act = (slot == active_slot)
            fill = ACCENT if is_act else "#1b2833"
            outline = ACCENT if is_act else "#2b3d4b"
            txt_c = SEL_TXT if is_act else FG
            key_c = "#5a2a12" if is_act else DIM
            d.rounded_rectangle((cx - 23, 142, cx + 23, 164), radius=5,
                                fill=fill, outline=outline)
            # English words are wider: keep them clear of the key number at the left
            shift, room = (4, 34) if i18n.is_english() else (2, 38)
            face = fit_font(11, is_act, text, room)
            d.text((cx + shift, 153), clip(face, text, room), font=face,
                   fill=txt_c, anchor="mm")
            d.text((cx - 20, 145), BOTTOM_KEYS[slot], font=font(8), fill=key_c, anchor="la")
            d.line((cx, 165, cx, H - 1), fill=ACCENT)

    def _toast_active(self):
        if not self.toast:          # None / False 都表示「没有提示」
            return False
        text, until, _color = self.toast
        return bool(text) and time.time() <= until

    def _toast_bar(self, d):
        if not self.toast:
            return
        text, until, color = self.toast
        if not text or time.time() > until:
            return
        # 条带 126~136：上沿让出行尾(125)，下沿接底栏(136)，9px 字正好不出边
        d.rectangle((0, 126, W, 136), fill=color)
        face = fit_font(9, True, text, 302)
        d.text((W // 2, 131), clip(face, text, 302), font=face,
               fill=SEL_TXT, anchor="mm")

    def _center_text(self, d, text, color=DIM, y=80):
        face = fit_font(12, False, text, 300 if i18n.is_english() else 286, 9)
        d.text((W // 2, y), clip(face, text, 300 if i18n.is_english() else 286),
               font=face, fill=color, anchor="mm")

    # 列表屏 -----------------------------------------------------

    @staticmethod
    def _error_is(err, message):
        """Match an OfflineError text in either language (Job cuts it at 70)."""
        return message[:70] in err or tr(message)[:70] in err

    def _error_headline(self):
        """把异常翻成一句人话，别让所有失败都长成「读取失败」。"""
        err = self.error or ""
        if self._error_is(err, "设备没联网，码库读不到"):
            return "码库要联网才能读"
        if self._error_is(err, "码库服务器没响应（网络通但连不上）"):
            return "码库服务器没响应"
        return "读取失败"

    def _error_hint(self):
        err = self.error or ""
        if self._error_is(err, "设备没联网，码库读不到"):
            return "先连上 Wi-Fi，再进这里"
        if self._error_is(err, "码库服务器没响应（网络通但连不上）"):
            return "稍后重试，或用已缓存的品牌"
        limit = 60 if i18n.is_english() else 22
        return (err[:limit] + "…") if len(err) > limit else err


    # ---------------------------------------------------------- 红外学习

    LEARN_REMOTE = irlearn.REMOTE_NAME

    def open_learn_types(self):
        """先选类目：类目决定问哪些键、按什么顺序问。"""
        self.items = self._learn_type_items()
        self.sel = 0
        self.go("learntypes")

    # ---------------------------------------------------------- 导入 Flipper Zero .ir

    def open_import(self):
        """文件浏览器：从上次导入的目录或主目录开始。"""
        home = os.path.expanduser("~")
        start = self.state.get("import_dir") or home
        self._import_history = []
        if not self._import_show(start) and start != home:
            self._import_show(home)

    def _import_show(self, path, sel=0):
        """列出一个目录；读不了就留在原处。"""
        path = os.path.abspath(path)
        try:
            folders, files = flipper_ir.list_folder(path)
        except OSError:
            self.toast_show("无法打开此目录", DANGER, 2.0)
            return False
        items = []
        parent = os.path.dirname(path)
        if parent != path:
            items.append({"tag": "目录", "label": "..", "kind": "import_dir", "data": parent})
        if not self._import_history:
            items += [{"tag": "U盘", "label": v, "kind": "import_dir", "data": v}
                      for v in flipper_ir.volumes() if v != path]
        items += [{"tag": "目录", "label": f, "kind": "import_dir", "data": os.path.join(path, f)}
                  for f in folders]
        items += [{"tag": "IR", "label": f, "sub": size, "kind": "import_file",
                   "data": os.path.join(path, f)} for f, size in files]
        self._import_path = path
        self._import_count = len(files)
        self.items = items
        self.go("import")
        self.sel = max(0, min(sel, len(items) - 1))
        self._clamp_view()
        return True

    def _import_open_dir(self, path):
        self._import_history.append((self._import_path, self.sel))
        if not self._import_show(path):
            self._import_history.pop()

    def _import_back(self):
        """返回上一个浏览过的目录；回到起点后再按就退回学习页。"""
        while self._import_history:
            path, sel = self._import_history.pop()
            if self._import_show(path, sel):
                return
        self.open_learn_types()

    def _import_file(self, path):
        try:
            data = flipper_ir.load(path)
        except (OSError, ValueError) as exc:
            self._import_failed(exc)
            return
        if self._import_store(data):
            self.state["import_dir"] = os.path.dirname(path)
            save_state(self.state)

    def _import_failed(self, exc):
        reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        self.toast_show(tr("导入失败：%s") % reason[:60], DANGER, 3.0)

    def _import_store(self, data):
        """存成自学遥控器，并在「我的遥控器」里选中它。"""
        try:
            name = irlearn.import_remote(data["title"], data["type"], data["keys"])
        except (OSError, ValueError) as exc:
            self._import_failed(exc)
            return False
        self.open_my_learned()
        self.sel = next((i for i, it in enumerate(self.items)
                         if it.get("kind") == "learned" and it["data"] == name), 0)
        self._clamp_view()
        text = tr("已导入「%s」· %d 键") % (data["title"], len(data["keys"]))
        if data["skipped"]:
            text += tr(" · 跳过 %d 个") % data["skipped"]
        self.toast_show(text, ACCENT, 3.0)
        return True

    # ---------------------------------------------------------- Flipper 数据库识别

    FLIP_IDLE_SEC = 120         # 这么久没信号就停止接收

    @staticmethod
    def _irdb():
        return flipper_db.Database(os.path.join(irlearn.DATA_DIR, "irdb"))

    def open_flipper_match(self, timings=None, origin="types"):
        """按原遥控器任意键，在离线数据库里找含有这些键的遥控器；多按几个键缩小范围。"""
        self.flip = {"stage": "listen", "origin": origin, "codes": [], "results": [], "left": 0,
                     "sel": 0, "view": 0, "err": None, "pending": timings, "progress": None,
                     "source": None, "heard_at": 0.0, "active_at": time.time()}
        self.go("flipper")
        if self._irdb().ready():
            self._flip_start()
        else:
            self._flip_setup()

    def _flip_setup(self):
        self.job.cancel()
        fl = self.flip
        fl["stage"] = "setup"
        fl["source"] = flipper_db.Database.find_zip(flipper_ir.volumes())
        self.dirty = True

    def _flip_install(self):
        fl = self.flip
        fl.update(stage="install", err=None, progress=None)
        self.dirty = True
        stop_event = threading.Event()

        def progress(step, value):
            shown = (step, int(value))
            if not stop_event.is_set() and fl.get("progress") != shown:
                fl["progress"] = shown
                self.dirty = True

        fl["stop"] = stop_event
        # 不把 stop_event 交给 Job：取消必须走 flipper_db.cancel，才能挡住已在发布的更新
        self.job.start("flip_install", "安装数据库",
                       lambda: self._irdb().install(fl["source"], progress, stop_event))

    def _flip_cancel_install(self):
        stop = self.flip.pop("stop", None)
        if stop is not None:
            flipper_db.cancel(stop)
        self.job.cancel()

    def _flip_start(self):
        """开始接收；从听码页带来的电源键波形直接算第一个键。"""
        fl = self.flip
        pending, fl["pending"] = fl.get("pending"), None
        self._flip_refresh()                # 数据库可能刚更新：旧结果不能再导入
        if pending:
            self._flip_add(pending)
        fl["active_at"] = time.time()
        self._flip_listen()

    def _flip_listen(self):
        fl = self.flip
        fl.update(stage="listen", err=None)
        self.dirty = True
        stop_event = threading.Event()
        self.job.start("flip_listen", "等待信号",
                       lambda: irlearn.capture_auto(20.0, stop_event=stop_event),
                       stop_event=stop_event)

    def _flip_done(self, kind, result, error):
        fl = getattr(self, "flip", None)
        if fl is None or self.screen != "flipper":
            return
        if kind == "flip_install":
            if error:
                fl["err"] = tr("安装失败：%s") % error
                self._flip_setup()
            else:
                self.toast_show("数据库已就绪", ACCENT, 2.0)
                self._flip_start()
            return
        if error:
            fl.update(stage="paused", err=error)
            return
        timings = (result or {}).get("timings")
        now = time.time()
        if timings:
            # 按住不放时的重复帧不算新按键，也不提示
            held = now - fl["heard_at"] < 1.0
            fl["heard_at"] = fl["active_at"] = now
            self._flip_add(timings, quiet=held)
        elif now - fl["active_at"] > self.FLIP_IDLE_SEC:
            fl["stage"] = "paused"
            return
        self._flip_listen()

    def _flip_refresh(self):
        """用已录的键重新搜索当前数据库。"""
        fl = self.flip
        try:
            results = self._irdb().search(fl["codes"]) if fl["codes"] else []
        except Exception as exc:  # noqa: BLE001
            self.toast_show(tr("数据库读取失败：%s") % str(exc)[:40], DANGER, 3.0)
            results = []
        self._flip_show(results)

    def _flip_show(self, results):
        fl = self.flip
        top = results[0]["hits"] if results else 0
        fl["left"] = sum(r["hits"] == top for r in results)
        fl["results"] = [dict(r, label=flipper_db.label(r["path"]),
                              type=flipper_ir.guess_category(r["path"], ())) for r in results[:60]]
        fl["sel"] = fl["view"] = 0
        self.dirty = True

    def _flip_add(self, timings, quiet=False):
        fl = self.flip
        code = flipper_db.signature(timings)
        if code and any(code[0] == c[0] for c in fl["codes"]):
            if not quiet:
                self.toast_show("这个键已经录过 · 换一个键", DIM, 1.6)
            return
        try:
            known = bool(code) and bool(self._irdb().search([code]))
            results = self._irdb().search(fl["codes"] + [code]) if known else []
        except Exception as exc:  # noqa: BLE001  索引损坏时允许重装，不影响主循环
            self.toast_show(tr("数据库读取失败：%s") % str(exc)[:40], DANGER, 3.0)
            return
        if not known:
            if not quiet:
                self.toast_show("数据库里没有这个键 · 换一个键试试", DIM, 2.0)
            return
        fl["codes"].append(code)
        self._flip_show(results)

    def _flip_import(self):
        fl = self.flip
        entry = fl["results"][fl["sel"]]
        self.job.cancel()
        try:
            data = self._irdb().load(entry["path"], entry["version"], fl["codes"])
        except Exception as exc:  # noqa: BLE001
            self._import_failed(exc)
            self._flip_refresh()
            self._flip_listen()
            return
        if self._import_store(data):
            self.flip = None
        else:
            self._flip_listen()

    def _flip_leave(self):
        if self.flip and self.flip.get("stop") is not None:
            self._flip_cancel_install()
        self.job.cancel()
        fl, self.flip = self.flip or {}, None
        if fl.get("origin") == "match_next" and getattr(self, "match", None):
            self.go("match_next")
        else:
            self.open_types("automatch")

    def _flip_key(self, name, value=1):
        fl = getattr(self, "flip", None)
        if fl is None:
            self.open_home()
            return
        if value == 2 and name not in ("4", "5", "UP", "DOWN", "F", "X"):
            return
        stage = fl["stage"]
        if name in ("ESC", "7"):
            if stage == "install":
                self._flip_cancel_install()     # 旧数据库保持原样
                self._flip_setup()
            elif stage == "setup" and self._irdb().ready():
                self._flip_start()          # 只是不更新，回到识别
            else:
                self._flip_leave()
            return
        if stage == "setup":
            if name in ("6", "ENTER"):
                self._flip_install()
            return
        if stage == "install":
            return
        if name == "R":
            self._flip_setup()
        elif name == "8":
            fl.update(codes=[], results=[], left=0, sel=0, view=0, active_at=time.time())
            self._flip_listen()
        elif name == "SPACE" or (name == "4" and not fl["results"]):
            if stage == "paused":
                fl["active_at"] = time.time()
                self._flip_listen()
        elif fl["results"]:
            rows, last = 5, len(fl["results"]) - 1
            step = {"4": -1, "UP": -1, "F": -1, "W": -1, "5": 1, "DOWN": 1, "X": 1, "S": 1,
                    "Z": -rows, "LEFT": -rows, "C": rows, "RIGHT": rows}.get(name)
            if step:
                fl["sel"] = max(0, min(last, fl["sel"] + step))
                fl["view"] = max(0, min(max(fl["view"], fl["sel"] - rows + 1), fl["sel"]))
                self.dirty = True
            elif name in ("6", "ENTER"):
                self._flip_import()

    def _draw_flipper(self, d):
        fl = getattr(self, "flip", None) or {}
        stage, results = fl.get("stage"), fl.get("results") or []
        heard = len(fl.get("codes") or [])
        right = (tr("%d 个键 · 剩 %d") % (heard, fl["left"])) if results else ""
        self._header(d, "Flipper 数据库", right)
        if stage == "setup":
            source = fl.get("source")
            self._center_text(d, "需要安装遥控器数据库 Flipper-IRDB", FG, y=42)
            self._center_text(d, (tr("使用 %s") % os.path.basename(source)) if source
                              else "从 GitHub 下载约 21 MB，需要联网", ACCENT, y=64)
            self._center_text(d, "只需一次 · 占用约 30 MB · 之后离线可用", DIM, y=86)
            if fl.get("err"):
                self._center_text(d, fl["err"], DANGER, y=110)
            self._footer(d, ["", "", "安装" if source else "下载", "返回", ""])
        elif stage == "install":
            step, value = fl.get("progress") or ("fetch", 0)
            text = (tr("正在读取数据… %d MB") if step == "fetch" else tr("正在建立索引… %d%%")) % value
            self._center_text(d, text, ACCENT, y=56)
            share = min(1.0, value / 21.0) if step == "fetch" else value / 100.0
            d.rounded_rectangle((40, 74, W - 40, 82), radius=3, fill=CARD, outline=CARD_BORDER)
            if share > 0.03:
                d.rounded_rectangle((40, 74, 40 + int((W - 80) * share), 82), radius=3, fill=ACCENT)
            self._center_text(d, "需要几分钟，请不要关闭应用", DIM, y=104)
            self._footer(d, ["", "", "", "取消", ""])
        elif not results:
            if stage == "paused":
                self._center_text(d, fl.get("err") or "已停止接收", DANGER if fl.get("err") else FG, y=56)
                self._center_text(d, "按 4 继续接收", DIM, y=84)
            else:
                self._center_text(d, "对准 Zero，短按原遥控器任意键", FG, y=50)
                self._center_text(d, "再按其他键逐步缩小范围", ACCENT_TXT, y=72)
                self._center_text(d, "信号源、Netflix 等少见的键最有效", DIM, y=94)
                if not self._toast_active():
                    d.text((8, 130), "R 更新数据库 · ESC 返回", font=font(9), fill=DIM, anchor="lm")
            self._footer(d, ["重听" if stage == "paused" else "", "", "", "返回", ""])
        else:
            for pos, y, h in zoom_rows(len(results), fl["sel"], 24, 126, 20, ZOOM_ROW_H + 2):
                entry, selected = results[pos], pos == fl["sel"]
                full = entry["hits"] == heard
                mid, chip_w, chip_h = y + (h - 2) / 2, (32 if selected else 26), (17 if selected else 14)
                if selected:
                    d.rounded_rectangle((4, y, W - 4, y + h - 2), radius=4, fill=ACCENT)
                d.rounded_rectangle((8, mid - chip_h / 2, 8 + chip_w, mid + chip_h / 2), radius=3,
                                    fill=SEL_TXT if selected else (GREEN_BG if full else CARD))
                d.text((8 + chip_w / 2, mid), "%d/%d" % (entry["hits"], heard), font=font(9 if selected else 8, True),
                       fill=ACCENT if selected else (GREEN if full else DIM), anchor="mm")
                sub = tr("%d 键") % entry["keys"]
                if entry["type"] != "自定义":
                    sub = "%s · %s" % (tr(entry["type"]), sub)
                sub_face = font(9 if selected else 8)
                label_x = 14 + chip_w
                room = W - 10 - int(sub_face.getlength(sub)) - 8 - label_x
                d.text((W - 10, mid), sub, font=sub_face, fill="#5a4433" if selected else DIM, anchor="rm")
                face = fit_font(ZOOM_FONT - 1, True, entry["label"], room, 11) if selected else font(11)
                d.text((label_x, mid), clip(face, entry["label"], room), font=face,
                       fill=SEL_TXT if selected else FG, anchor="lm")
            if not self._toast_active():
                d.text((8, 130), "已停止接收 · 空格继续" if stage == "paused"
                       else "继续按原遥控器缩小范围 · Enter 导入", font=font(9), fill=DIM, anchor="lm")
            self._footer(d, ["上", "下", "导入", "返回", "重来"])
        self._toast_bar(d)

    def _learn_type_items(self):
        # 顶部放「随手录单键」（吸收官方固件极简录单条优势），下方保留全部整机模板学习
        out = [{
            "tag": "单键",
            "label": "随手录单键",
            "sub": "录一条再选去向",
            "kind": "quick_learn",
        }]
        names = [t for t in getattr(irlearn, "TYPE_KEYS", {}) if t != "自定义"]
        for t in names:
            n = len(irlearn.keys_for(t))
            out.append({
                "tag": "整机",
                "label": t,
                "sub": tr("%d 键") % n if n else "自己指定",
                "kind": "learntype",
            })
        return out

    # ---------------------------------------------------------- 随手录单键（极简学习 + 去向选配）

    def start_quick_learn(self):
        """类似官方固件的极简单键学习：先录原始波形，试发确认后再选存为快捷单键/补录/新建。"""
        self.qlearn = {
            "stage": "waiting",
            "timings": None,
            "freq": 38000,
            "desc": "",
            "remain": None,
            "err": None,
            "dest_sel": 0,
            "label_idx": 0,
            "custom": "",
            "remotes": [],
            "rem_sel": 0,
            "keys": [],
            "key_sel": 0,
        }
        self.go("quick_learn")
        self._qlearn_capture()

    def _qlearn_capture(self):
        ql = getattr(self, "qlearn", None)
        if ql is None:
            return
        ql["stage"] = "waiting"
        ql["timings"] = None
        ql["desc"] = ""
        ql["err"] = None
        ql["remain"] = None
        self.dirty = True
        stop_event = threading.Event()
        self.job.start(
            "qlearn", "等待红外信号",
            lambda: irlearn.capture_auto(20.0, on_tick=self._qlearn_tick_in,
                                         stop_event=stop_event),
            stop_event=stop_event,
        )

    def _qlearn_tick_in(self, remain):
        ql = getattr(self, "qlearn", None)
        if ql is None or ql.get("stage") != "waiting":
            return
        sec = max(0, int(remain + 0.99))
        if ql.get("remain") != sec:
            ql["remain"] = sec
            self.dirty = True

    def _qlearn_done(self, result, error=None):
        ql = getattr(self, "qlearn", None)
        if ql is None:
            return
        if error or not result:
            ql["stage"] = "paused"
            ql["err"] = "没收到信号 · 按 4 重录"
            ql["remain"] = None
            self.dirty = True
            return
        if isinstance(result, dict):
            timings = result.get("timings") or []
        else:
            timings = irlearn.to_timings(result)
        if not timings:
            ql["stage"] = "paused"
            ql["err"] = "波形太短 · 按 4 重录"
            self.dirty = True
            return
        ql["timings"] = timings
        ql["freq"] = irlearn.guess_frequency(timings)
        ql["desc"] = irlearn.describe(timings)
        ql["stage"] = "captured"
        ql["remain"] = None
        ql["err"] = None
        self.dirty = True

    def _qlearn_test_send(self):
        ql = getattr(self, "qlearn", None)
        if not ql or not ql.get("timings"):
            return
        timings = list(ql["timings"])
        freq = ql.get("freq") or 38000
        self._add_sending(1)

        def runner():
            try:
                with self.send_lock:
                    irlearn.play(freq=freq, timings=timings)
                self.toast = ("已试发 · 确认电器有反应", time.time() + 1.8, ACCENT)
            except Exception as exc:  # noqa: BLE001
                self.toast = (tr("试发失败: %s") % str(exc)[:36], time.time() + 2.5, DANGER)
            finally:
                self._add_sending(-1)

        threading.Thread(target=runner, daemon=True).start()

    def _qlearn_existing_remotes(self):
        out = []
        for r in self.state.get("saved", []):
            mid = r.get("mid")
            if mid and r.get("kind") != "state":
                out.append({
                    "kind": "saved",
                    "id": mid,
                    "vendor": r.get("vendor"),
                    "category": r.get("category"),
                    "label": r.get("label") or mid,
                    "sub": "在线",
                })
        try:
            for name, _tname, nkeys in irlearn.list_learned():
                out.append({
                    "kind": "learned",
                    "id": name,
                    "label": name.replace("自学·", ""),
                    "sub": tr("自学 %d键") % nkeys,
                })
        except Exception:
            pass
        return out

    def _override_choices(self, names, footer, grid):
        """显示实际键名和物理底栏键号，重名标签也能区分。"""
        ql = self.qlearn
        rem = ql["remotes"][ql["rem_sel"]]
        slots = {key: BOTTOM_KEYS[i] for i, (_, key) in enumerate(footer) if key}
        # 同义键可能未被选中，九宫格也有不可用占位。只列真正可触发的键，
        # 但判定旧版别名歧义仍用整张码表。
        available = set(names)
        keys = list(dict.fromkeys(k for k in [*slots, *grid, *"12390"] if k in available))
        if not keys:
            self.toast_show("此遥控器没有可补录的按键", DIM, 2.0)
            return False
        selected = self.ir_keys[self.grid_sel] if ql.get("direct") and self.grid_sel < len(self.ir_keys) else None
        overrides = irlearn.list_overrides(rem["id"])
        ql["keys"] = [(key, ir_label(key)) for key in keys]
        ql["key_sel"] = keys.index(selected) if selected in keys else 0
        ql["key_names"] = list(names)
        ql["slots"] = slots
        ql["overridden"] = {k for k in keys if irlearn.override_name(overrides, k, names) is not None}
        ql["stage"] = "pick_key"
        self.dirty = True
        return True

    def _save_qlearn_target(self):
        ql = self.qlearn
        rem = ql["remotes"][ql["rem_sel"]]
        raw, label = ql["keys"][ql["key_sel"]]
        try:
            if rem["kind"] == "saved":
                irlearn.store_override(rem["id"], raw, ql["timings"], ql["freq"], ql["key_names"])
            else:
                irlearn.store_key(raw, ql["timings"], ql["freq"], rem["id"])
        except Exception as exc:
            self.toast_show(tr("补录失败 · 6 重试 %s") % str(exc)[:26], DANGER, 2.2)
            return
        self.qlearn = None
        if ql.get("direct"):
            self.go("remote")
        else:
            self.open_my_learned()
        self.toast_show(tr("已补录到「%s」的%s键") % (rem["label"][:10], label), ACCENT, 2.4)

    def _qlearn_key(self, name, value=1):
        ql = getattr(self, "qlearn", None)
        if ql is None:
            self.open_learn_types()
            return
        if value == 2 and name not in ("4", "5", "UP", "DOWN"):
            return
        stage = ql.get("stage")
        if ql.get("direct") and name in ("ESC", "7") and stage != "restore":
            self.job.cancel()
            self.qlearn = None
            self.go("remote")
            return
        if stage in ("waiting", "paused"):
            if name in ("ESC", "7", "8") and not ql.get("direct"):
                self.job.cancel()
                self.qlearn = None
                self.open_learn_types()
            elif name in ("4", "SPACE"):
                self.job.cancel()
                self._qlearn_capture()
            return
        if stage == "captured":
            if name in ("ESC", "7", "8") and not ql.get("direct"):
                self.qlearn = None
                self.open_learn_types()
            elif name == "4":
                self._qlearn_capture()
            elif name in ("5", "SPACE"):
                self._qlearn_test_send()
            elif name in ("6", "ENTER"):
                if ql.get("direct"):
                    self._save_qlearn_target()
                    return
                ql["stage"] = "dest"
                ql["dest_sel"] = 0
                self.dirty = True
            return
        if stage == "dest":
            if name in ("4", "UP", "F", "W"):
                ql["dest_sel"] = (ql["dest_sel"] - 1) % 3
                self.dirty = True
            elif name in ("5", "DOWN", "X", "S"):
                ql["dest_sel"] = (ql["dest_sel"] + 1) % 3
                self.dirty = True
            elif name in ("ESC", "7"):
                ql["stage"] = "captured"
                self.dirty = True
            elif name in ("6", "ENTER"):
                sel = ql["dest_sel"]
                if sel == 0:
                    ql["stage"] = "name_single"
                    ql["label_idx"] = 0
                    ql["custom"] = ""
                    self.dirty = True
                elif sel == 1:
                    rems = self._qlearn_existing_remotes()
                    if not rems:
                        self.toast_show("还没有可补录的遥控器 · 先存为快捷单键", DIM, 2.0)
                        return
                    ql["remotes"] = rems
                    ql["rem_sel"] = 0
                    ql["stage"] = "pick_remote"
                    self.dirty = True
                else:
                    timings = list(ql["timings"])
                    self.start_learn("电视", pre_power=timings)
            return
        if stage == "name_single":
            if name in ("4", "UP"):
                ql["label_idx"] = (ql["label_idx"] - 1) % len(SINGLE_LABELS)
                self.dirty = True
            elif name in ("5", "DOWN"):
                ql["label_idx"] = (ql["label_idx"] + 1) % len(SINGLE_LABELS)
                self.dirty = True
            elif name in ("ESC", "7"):
                ql["stage"] = "dest"
                self.dirty = True
            elif name == "8":
                ql["custom"] = ""
                self.dirty = True
            elif name == "BACKSPACE":
                if ql["custom"]:
                    ql["custom"] = ql["custom"][:-1]
                    self.dirty = True
            elif name in ("6", "ENTER"):
                label = (ql["custom"] or SINGLE_LABELS[ql["label_idx"]]).strip()
                try:
                    saved_name = irlearn.store_single(
                        label, ql["timings"], ql.get("freq") or 38000
                    )
                    self.qlearn = None
                    self.open_my_learned()
                    self.toast_show(tr("已存快捷单键「%s」") % saved_name[:14], ACCENT, 2.2)
                except Exception as exc:  # noqa: BLE001
                    self.toast_show(tr("保存失败: %s") % str(exc)[:32], DANGER, 2.2)
            elif len(name) == 1 and name.isalnum() and len(ql["custom"]) < 12:
                ql["custom"] += name.upper() if name.isalpha() and not ql["custom"] else name.lower()
                self.dirty = True
            return
        if stage == "pick_remote":
            rems = ql.get("remotes") or []
            if name in ("4", "UP", "F", "W") and rems:
                ql["rem_sel"] = (ql["rem_sel"] - 1) % len(rems)
                self.dirty = True
            elif name in ("5", "DOWN", "X", "S") and rems:
                ql["rem_sel"] = (ql["rem_sel"] + 1) % len(rems)
                self.dirty = True
            elif name in ("ESC", "7"):
                ql["stage"] = "dest"
                self.dirty = True
            elif name in ("6", "ENTER") and rems:
                rem = rems[ql["rem_sel"]]
                if rem["kind"] == "saved":
                    data = miir.cached_remote(rem["id"], rem.get("vendor")) or {}
                    names = filter_remote_keys(data.get("keys"))
                    if not names or is_state_table(data):
                        self.toast_show("无可补录键 · 请先打开该遥控器加载码表", DIM, 2.5)
                        return
                    _, footer, grid = prepare_remote_view(names, rem.get("category"))
                    self._override_choices(names, footer, grid)
                    return
                else:
                    tname = (irlearn.remote_meta(rem["id"]).get("type") or "电视")
                    have = {ir_label(k): k for k, _ in irlearn.remote_keys(rem["id"])}
                    ql["keys"] = [(have.get(k, k), k) for k in (irlearn.keys_for(tname) or ["电源", "音量+", "音量-", "自定义1"])]
                ql["key_sel"] = 0
                ql["stage"] = "pick_key"
                self.dirty = True
            return
        if stage == "pick_key":
            keys = ql.get("keys") or []
            if name in ("4", "UP", "F", "W") and keys:
                ql["key_sel"] = (ql["key_sel"] - 1) % len(keys)
                self.dirty = True
            elif name in ("5", "DOWN", "X", "S") and keys:
                ql["key_sel"] = (ql["key_sel"] + 1) % len(keys)
                self.dirty = True
            elif name in ("ESC", "7"):
                ql["stage"] = "pick_remote"
                self.dirty = True
            elif name == "8" and ql.get("direct") and keys:
                if keys[ql["key_sel"]][0] in ql["overridden"]:
                    ql["stage"] = "restore"
                    self.dirty = True
            elif name in ("6", "ENTER") and keys:
                if ql.get("direct"):
                    self._qlearn_capture()
                else:
                    self._save_qlearn_target()
            return
        if stage == "restore":
            if name in ("ESC", "7"):
                ql["stage"] = "pick_key"
                self.dirty = True
            elif name in ("6", "ENTER"):
                rem = ql["remotes"][ql["rem_sel"]]
                raw, label = ql["keys"][ql["key_sel"]]
                try:
                    irlearn.restore_override(rem["id"], raw, ql["key_names"])
                except OSError as exc:
                    self.toast_show(tr("还原失败 %s") % str(exc)[:26], DANGER, 2.2)
                    return
                self.qlearn = None
                self.go("remote")
                self.toast_show(tr("「%s」已还原") % label, ACCENT, 2.0)

    def _draw_qlearn(self, d):
        ql = getattr(self, "qlearn", None) or {}
        stage = ql.get("stage") or "waiting"
        direct = ql.get("direct")
        title = tr("补录 · %s") % ql["keys"][ql["key_sel"]][1] if direct else "随手录单键"
        if stage in ("waiting", "paused"):
            rem = ql.get("remain")
            status = (tr("%d 秒") % rem) if rem is not None else "等待信号"
            self._header(d, title, "已暂停" if stage == "paused" else status, ACCENT)
            self._center_text(d, "已停止接收" if stage == "paused" else "对准红外接收窗按一下原遥控器按键", FG, y=56)
            self._center_text(d, ql.get("err") or "任何红外遥控器都能录 · 录完再选去向",
                              DANGER if ql.get("err") else DIM, y=82)
            self._footer(d, ["重录", "", "", "返回", ""])
        elif stage == "captured":
            self._header(d, title + tr(" · 已录到"), tr("%d段") % len(ql.get("timings") or []), GREEN)
            self._center_text(d, ql.get("desc") or "已捕获原始波形", ACCENT, y=54)
            prompt = tr("保存到当前键") if direct else tr("选择保存去向")
            self._center_text(d, tr("按 5 试发验证电器反应 · 按 6 ") + prompt, DIM, y=82)
            self._footer(d, ["重录", "试发", "保存" if direct else "选去向", "返回", ""])
        elif stage == "restore":
            self._header(d, "恢复原码", "", DANGER)
            self._center_text(d, title, FG, y=44)
            self._center_text(d, "将删除此键的补录波形", DANGER, y=72)
            self._center_text(d, "按 6 确认还原 · 按 7 取消", DIM, y=98)
            self._footer(d, ["", "", "还原", "取消", ""])
        elif stage == "dest":
            self._header(d, "这条信号存到哪？", "", ACCENT)
            opts = [
                ("存为快捷单键", "在「我的遥控器」一键直发"),
                ("补录到已有遥控器", "替换/补充某遥控器的单个键"),
                ("新建整机自学遥控", "以此键开头继续逐键克隆"),
            ]
            sel = ql.get("dest_sel", 0)
            for i, (t, sub) in enumerate(opts):
                y = 30 + i * 32
                active = (i == sel)
                d.rounded_rectangle((8, y, W - 8, y + 27), radius=4,
                                    fill=ACCENT if active else CARD,
                                    outline=ACCENT if active else CARD_BORDER)
                d.text((16, y + 13), t, font=font(11, active),
                       fill=SEL_TXT if active else FG, anchor="lm")
                d.text((W - 14, y + 13), clip(font(9), sub, 155), font=font(9),
                       fill="#4a3020" if active else DIM, anchor="rm")
            self._footer(d, ["上", "下", "确定", "返回", ""])
        elif stage == "name_single":
            idx = ql.get("label_idx", 0)
            preview = (ql.get("custom") or SINGLE_LABELS[idx]).strip()
            self._header(d, "给快捷单键起名", "", ACCENT)
            d.rounded_rectangle((8, 25, W - 8, 49), radius=4, fill=CARD, outline=ACCENT)
            d.text((14, 37), clip(font(13, True), preview, 290), font=font(13, True), fill=FG, anchor="lm")
            d.text((10, 55), "4/5 选常用名 · 或直接打字自定义：", font=font(9), fill=DIM, anchor="lt")
            cw, ch, gx, gy = 70, 22, 6, 6
            x0, y0 = (W - (4 * cw + 3 * gx)) // 2, 70
            for i, tag in enumerate(SINGLE_LABELS):
                col, row = i % 4, i // 4
                x = x0 + col * (cw + gx)
                y = y0 + row * (ch + gy)
                sel = (i == idx and not ql.get("custom"))
                d.rounded_rectangle((x, y, x + cw, y + ch), radius=4,
                                    fill=ACCENT if sel else CARD,
                                    outline=ACCENT if sel else CARD_BORDER)
                d.text((x + cw // 2, y + ch // 2), tag, font=font(10, sel),
                       fill=SEL_TXT if sel else FG, anchor="mm")
            self._footer(d, ["上", "下", "保存", "返回", "清空"])
        elif stage == "pick_remote":
            rems = ql.get("remotes") or []
            sel = ql.get("rem_sel", 0)
            self._header(d, "选要补录的遥控器", "%d/%d" % (sel + 1, max(1, len(rems))), ACCENT)
            for pos, y, h in zoom_rows(len(rems), sel, 26, 126, 20, ZOOM_ROW_H + 2):
                rem, active = rems[pos], pos == sel
                mid = y + (h - 2) / 2
                d.rounded_rectangle((6, y, W - 6, y + h - 2), radius=4 if active else 3,
                                    fill=ACCENT if active else CARD)
                face = fit_font(ZOOM_FONT - 1, True, rem["label"], 210, 11) if active else font(11)
                d.text((12, mid), clip(face, rem["label"], 210),
                       font=face, fill=SEL_TXT if active else FG, anchor="lm")
                d.text((W - 12, mid), rem["sub"], font=font(10 if active else 9),
                       fill="#4a3020" if active else DIM, anchor="rm")
            self._footer(d, ["上", "下", "选定", "返回", ""])
        elif stage == "pick_key":
            keys = ql.get("keys") or []
            sel = ql.get("key_sel", 0)
            self._header(d, "选要替换/补录的键", "%d/%d" % (sel + 1, max(1, len(keys))), ACCENT)
            replaced = ql.get("overridden", ())
            for pos, y, h in zoom_rows(len(keys), sel, 26, 126, 20, ZOOM_ROW_H + 2):
                (raw, kdisp), active = keys[pos], pos == sel
                mid = y + (h - 2) / 2
                d.rounded_rectangle((6, y, W - 6, y + h - 2), radius=4 if active else 3,
                                    fill=ACCENT if active else CARD)
                slot = ql.get("slots", {}).get(raw)
                label = ("%s · " % slot if slot else "") + kdisp
                if str(raw) != kdisp:
                    label += "  " + str(raw)
                face = fit_font(ZOOM_FONT - 1, True, label, 244, 11) if active else font(11)
                d.text((12, mid), clip(face, label, 244), font=face,
                       fill=SEL_TXT if active else FG, anchor="lm")
                if raw in replaced:
                    d.text((W - 12, mid), "已补录", font=font(10 if active else 9),
                           fill=SEL_TXT if active else GREEN, anchor="rm")
            restore = direct and keys and keys[sel][0] in replaced
            self._footer(d, ["上", "下", "录制" if direct else "写入", "返回", "还原" if restore else ""])
        self._toast_bar(d)

    def _resume_learn(self, name):
        """按已存类目和键集恢复，跳过已有按键，补齐上次跳过或未完成的按键。"""
        meta = irlearn.remote_meta(name)
        if not meta:
            self.toast_show("找不到这套遥控器", DANGER, 2.0)
            return
        self.start_learn(meta.get("type") or "自定义", resume=name)

    def start_learn(self, type_name="自定义", pre_power=None, resume=None):
        """一次独立学习会话：新建一套自学遥控器，再一键一键跟着学。

        若从听码匹配兜底转入并带入已录电源键波形（pre_power），直接写入首键并从第 2 键继续学。
        """
        try:
            name = resume or irlearn.new_remote(type_name)
        except Exception as exc:
            self.toast_show(tr("无法新建 · %s") % str(exc)[:26], DANGER, 2.4)
            return
        keys = irlearn.keys_for(type_name)
        used = {ir_label(k) for k, _ in irlearn.remote_keys(name)} if resume else set()
        first_key = next((k for k in keys if k not in used), None)
        if not first_key:
            self.toast_show("这套的键都学完了", FG, 2.0)
            return
        self.LEARN_REMOTE = name
        self.qlearn = None
        self.match = None
        self.learn = {"stage": "idle", "timings": None, "desc": "", "freq": 38000,
                      "key": first_key, "err": None,
                      "type": type_name, "keys": keys, "skipped": set()}
        self.go("learn")
        if pre_power:
            self.learn["timings"] = list(pre_power)
            self.learn["freq"] = irlearn.guess_frequency(pre_power)
            self.learn_advance()
            if self.learn and self.learn["stage"] == "waiting":
                self.toast_show(tr("已带入「%s」键 · 继续录下一键") % first_key, ACCENT, 2.0)
            return
        self.learn_capture()

    def learn_capture(self):
        lr = getattr(self, "learn", None)
        if lr is None:
            return
        lr["stage"] = "waiting"
        lr["timings"] = None
        lr["desc"] = ""
        lr["err"] = None
        lr["remain"] = None
        self.dirty = True
        stop_event = threading.Event()
        self.job.start(
            "learn", "等待信号",
            lambda: irlearn.capture_auto(20.0, on_tick=self._learn_tick_in,
                                         stop_event=stop_event),
            stop_event=stop_event,
        )

    def _learn_tick_in(self, remain):
        """后台抓取线程的心跳：只在整秒变化时标脏重绘，避免 10 FPS 空转耗 CPU。"""
        lr = getattr(self, "learn", None)
        if lr is None or lr.get("stage") != "waiting":
            return
        sec = max(0, int(remain + 0.99))
        if lr.get("remain") != sec:
            lr["remain"] = sec
            self.dirty = True

    def _learn_done(self, result, error=None):
        lr = getattr(self, "learn", None)
        if lr is None:
            return
        if error or not result or (isinstance(result, dict) and not result.get("timings")):
            if error:
                msg = str(error).replace("\n", " ").strip()
                lr["last_err"] = msg[:120]
                irlearn.write_log("learn err: %s" % msg[:200])
            lr["retries"] = int(lr.get("retries") or 0) + 1
            lr["remain"] = None
            if self.screen == "learn" and lr["retries"] <= 6:
                self.toast_show("读取失败 · 自动重试" if error else "没听到 · 再按一次", DIM, 2.0)
                self.learn_capture()
            else:
                lr["stage"] = "paused"
                lr["err"] = "读取失败" if error else "未收到信号"
                self.toast = None
                self.dirty = True
            return
        lr["retries"] = 0
        lr["remain"] = None
        if isinstance(result, dict):
            lr["scancode"] = result.get("scancode") or 0
            lr["src"] = result.get("src") or "raw"
            lr["timings"] = result.get("timings") or []
        else:
            lr["scancode"] = 0
            lr["src"] = "raw"
            lr["timings"] = irlearn.to_timings(result)
        lr["freq"] = irlearn.guess_frequency(lr["timings"])
        lr["desc"] = irlearn.describe(lr["timings"])
        lr["stage"] = "captured"
        exclude = set(lr.get("skipped") or ())
        if lr.get("key"):
            exclude.add(lr["key"])
        lr["next_key"] = self._learn_next_key(exclude)
        lr["advance_at"] = time.time() + 1.2      # 跟读：停 1.2 秒自动存并跳到下一个
        self.toast_show(tr("收到 %s") % lr["desc"], FG, 1.2)

    def _learn_send(self, timings, freq):
        key_name = (getattr(self, "learn", None) or {}).get("key") or "当前键"
        self._add_sending(1)

        def runner():
            try:
                # 试发与「我的遥控器」共用同一底层与发送锁；失败时绝不提示成功。
                with self.send_lock:
                    irlearn.play(freq or 38000, list(timings))
                self.toast_show(tr("已试发：%s") % key_name, ACCENT, 1.2)
            except Exception as exc:  # noqa: BLE001
                self.toast_show(tr("试发失败：%s") % str(exc)[:26], DANGER, 3.0)
            finally:
                self._add_sending(-1)

        threading.Thread(target=runner, daemon=True).start()

    def _learn_key(self, name):
        lr = getattr(self, "learn", None)
        if lr is None:
            self.go("types")
            return
        if name in ("ESC", "8"):
            self.finish_learn()
            return
        elif lr["stage"] == "paused" and name in ("4", "UP", "F"):
            lr["retries"] = 0
            self.learn_capture()
        elif lr["stage"] == "save_failed" and name == "5":
            return
        elif name == "5":
            self.learn_skip()
        elif name in ("7", "SPACE"):
            self.learn_redo()
        elif name in ("4", "UP", "F"):
            if lr.get("timings"):
                self._learn_send(lr["timings"], lr.get("freq") or 38000)
        elif name in ("6", "ENTER"):
            # 6 = 保存并结束这套：已经收到信号就存下来，然后立刻收工
            if lr["stage"] == "save_failed" and not lr.get("finish_after_retry"):
                self.learn_advance()
                return
            if lr.get("timings"):
                lr["finish_after_retry"] = True
                if not self._learn_save_current():
                    return
            self.finish_learn()
        else:
            self.dirty = True

    def _learn_save_current(self):
        """把当前抓到的码存进码库，返回是否成功。"""
        lr = getattr(self, "learn", None)
        if lr is None or not lr.get("timings"):
            return False
        try:
            irlearn.store_key(lr["key"], lr["timings"],
                              lr.get("freq") or 38000, self.LEARN_REMOTE)
        except Exception as exc:  # noqa: BLE001
            lr["err"] = tr("保存失败：%s") % str(exc)[:26]
            lr["stage"] = "save_failed"
            lr["advance_at"] = 0.0
            self.toast = None
            self.dirty = True
            return False
        lr["stage"] = "saved"
        lr["saved_at"] = time.time()
        return True

    def learn_advance(self):
        """存完当前键，取下一个键名，继续等信号。"""
        lr = getattr(self, "learn", None)
        if lr is None:
            return
        if not self._learn_save_current():
            lr["err"] = lr.get("err") or "还没收到信号"
            return
        lr["key"] = self._learn_next_key(lr.get("skipped") or set())
        if not lr["key"]:
            # 类目表问完了：自动收工，不再摆一个空键名让人干等
            self.finish_learn(completed=True)
            return
        self.learn_capture()

    def _learn_next_key(self, skipped=()):
        """按 KEY_NAMES 顺序挑下一个还没录、也没被跳过的键名。"""
        lr = getattr(self, "learn", None) or {}
        try:
            used = {ir_label(k) for k, _ in irlearn.remote_keys(self.LEARN_REMOTE)}
        except Exception:
            used = set()
        for k in self._learn_keys():
            if k not in used and k not in skipped:
                return k
        return ""          # 类目表问完了就收工，不再造「键N」这种不存在的名字

    def learn_skip(self):
        """跳过当前这个键（原遥控器上没这个键），直接等下一个；若已是末键则自动收工。"""
        lr = getattr(self, "learn", None)
        if lr is None:
            return
        self.job.cancel()
        lr["retries"] = 0
        skipped = lr.setdefault("skipped", set())
        if lr.get("key"):
            skipped.add(lr["key"])
        lr["key"] = self._learn_next_key(skipped)
        if not lr["key"]:
            self.finish_learn(completed=True)
            return
        self.learn_capture()

    def learn_redo(self):
        """重录当前键或上一已存键。替换成功前保留原波形，用户可随时退出。"""
        lr = getattr(self, "learn", None)
        if lr is None:
            return
        self.job.cancel()
        lr["retries"] = 0
        lr.pop("finish_after_retry", None)
        if lr.get("stage") in ("captured", "paused", "save_failed"):
            lr["advance_at"] = 0.0
            self.learn_capture()
            return
        try:
            keys = [k for k, _ in irlearn.remote_keys(self.LEARN_REMOTE)]
        except Exception:
            keys = []
        if keys:
            lr["key"] = keys[-1]
        self.learn_capture()

    def _learn_tick(self):
        """跟读的核心：抓到了就自己往前走，不用人按键。"""
        lr = getattr(self, "learn", None)
        if lr is None or lr.get("stage") != "captured":
            return
        at = lr.get("advance_at") or 0.0
        if not at:
            return
        left = max(0, int(at - time.time() + 0.99))
        if lr.get("left") != left:
            lr["left"] = left
            self.dirty = True
        if time.time() >= at:
            lr["advance_at"] = 0.0
            self.learn_advance()

    def _draw_learn(self, d):
        lr = getattr(self, "learn", None) or {}
        try:
            learned = len(irlearn.remote_keys(self.LEARN_REMOTE))
        except Exception:
            learned = 0
        self._header(d, "学习遥控器", (tr("%d 键") % learned) if learned else "")
        stage = lr.get("stage")
        if stage in ("paused", "save_failed"):
            self._center_text(d, lr.get("err") or "", DANGER, y=40)
            key = lr.get("key") or ""
            if stage == "paused":
                self._center_text(d, tr("「%s」接收已暂停") % key, FG, y=68)
                self._center_text(d, "4 继续 · 7 重录 · 8 退出", DIM, y=98)
                self._footer(d, ["继续", "跳过", "结束", "重录", "退出"])
            else:
                self._center_text(d, tr("「%s」波形仍在 · 按 6 重试") % key, FG, y=68)
                self._center_text(d, "重录或退出将放弃这次波形", DIM, y=98)
                self._footer(d, ["试发", "", "重试", "重录", "退出"])
            self._toast_bar(d)
            return
        if stage == "waiting":
            # 提示在前：先告诉用户「按哪个键」，再等信号（不做事后猜测）
            key_now = lr.get("key") or ""
            _keys = self._learn_keys()
            try:
                idx, total = _keys.index(key_now) + 1, len(_keys)
            except ValueError:
                idx, total = 0, len(_keys)
            if not key_now:
                self._center_text(d, "这套的键都学完了", FG, y=44)
                self._center_text(d, "按 6 保存并退出", ACCENT, y=70)
                hint = "6 保存·退出"
                d.text((8, 124), hint, font=font(9), fill=DIM, anchor="lm")
                self._footer(d, ["", "", "保存", "", "返回"])
                self._toast_bar(d)
                return
            d.text((W // 2, 34), tr("请按「%s」键") % key_now, font=font(15, True),
                   fill=ACCENT, anchor="mm")
            self._center_text(d, tr("对准设备 · 第 %d/%d 个") % (idx, total), DIM, y=58)
            remain = lr.get("remain")
            if remain is None:
                self._center_text(d, "正在听…", FG, y=80)
            else:
                self._center_text(d, tr("正在听… %d 秒") % int(remain + 0.99), FG, y=80)
            if lr.get("retries"):
                self._center_text(d, tr("已重听 %d 次") % int(lr["retries"]), DIM, y=98)
            hint = "8 返回"
        elif stage == "captured":
            d.text((W // 2, 40), tr("识别成功「%s」") % (lr.get("key") or ""),
                   font=font(14, True), fill=FG, anchor="mm")
            self._center_text(d, lr.get("desc") or "", DIM, y=64)
            nxt = lr.get("next_key") or ""
            if nxt:
                self._center_text(d, tr("下一个：%s") % nxt, ACCENT, y=86)
            hint = "4 试发 · 7 重录 · 8 返回"
        elif stage == "saved":
            self._center_text(d, "已存进码库", FG, y=44)
            self._center_text(d, tr("接着录「%s」") % (lr.get("key") or ""), ACCENT, y=70)
            hint = "7 继续录 · 8 返回"
        else:
            self._center_text(d, lr.get("err") or "还没收到信号", DIM, y=44)
            self._center_text(d, "按 7 开始录", ACCENT, y=70)
            hint = "7 录一个 · 8 返回"
        d.text((8, 124), hint, font=font(9), fill=DIM, anchor="lm")
        self._footer(d, ["试发", "跳过", "保存", "重录", "返回"])
        self._toast_bar(d)

    # ------------------------------------------------------ 听码匹配

    def _learn_keys(self):
        lr = getattr(self, "learn", None) or {}
        keys = lr.get("keys")
        if keys:
            return list(keys)
        return irlearn.keys_for(lr.get("type") or "自定义")

    def finish_learn(self, completed=False):
        """ESC：结束这次会话，立刻释放红外接收口，学了几个就存几个。"""
        self.job.cancel()
        lr = getattr(self, "learn", None) or {}
        name = lr.get("remote") or self.LEARN_REMOTE
        self.learn = None
        try:
            n = len(irlearn.remote_keys(name))
        except Exception:
            n = 0
        if n:
            head = "学习完成" if completed else "已保存"
            self.toast_show(tr("%s「%s」· %d 键") % (head, name, n), FG, 2.6)
        else:
            try:
                irlearn.delete_remote(name)
            except Exception:
                pass
            self.toast_show("没录到键，这套不保存", DIM, 2.2)
        self._build_items()
        self.open_home()

    def open_my_learned(self, keep_tab=False):
        """我的遥控器（分类收藏夹）：在线 + 自学整机 + 快捷单键，顶部动态类目 Tab。"""
        items = []
        for r in self.state.get("saved", []):
            mid = r.get("mid")
            if not mid:
                continue
            cat = (r.get("category") or "其他").strip() or "其他"
            short_id = self._short_mid(mid)
            sub = r.get("sub") or ""
            if short_id and short_id not in sub:
                nkeys = r.get("keys")
                sub = ("%s · %d键" % (short_id, nkeys)) if nkeys else short_id
            items.append({
                "tag": "在线",
                "category": cat,
                "label": r.get("label") or mid,
                "sub": sub or r.get("brand", ""),
                "kind": "saved_model",
                "data": {
                    "id": mid, "name": r.get("label") or mid,
                    "vendor": r.get("vendor"), "kind": r.get("kind"),
                    "category": cat,
                },
            })
        try:
            rows, singles = irlearn.list_all_local()
        except Exception:
            rows, singles = [], []
        for name, tname, nkeys in rows:
            cat = (tname or "自学").strip() or "自学"
            items.append({
                "tag": "自学",
                "category": cat,
                "label": name.replace("自学·", ""),
                "sub": tr("%d 键") % nkeys,
                "kind": "learned",
                "data": name,
            })
        for name, cat, _freq, nseg in singles:
            items.append({
                "tag": "单键",
                "category": "单键",
                "label": name,
                "sub": "一键发",
                "kind": "single",
                "data": name,
            })
        if not items:
            self.toast_show("还没有收藏的遥控器 · 先配对或学习一个", DIM, 2.0)
            self.open_home()
            return
        self._my_all_items = items
        tabs = ["全部"]
        for it in items:
            c = it.get("category") or "其他"
            if c not in tabs:
                tabs.append(c)
        prev_tab = (self.my_tabs[self.my_tab]
                    if keep_tab and getattr(self, "my_tabs", None)
                    and 0 <= getattr(self, "my_tab", 0) < len(self.my_tabs)
                    else "全部")
        self.my_tabs = tabs
        self.my_tab = tabs.index(prev_tab) if prev_tab in tabs else 0
        self._my_apply_tab()
        self.go("mylearned")

    def _my_apply_tab(self):
        tabs = getattr(self, "my_tabs", ["全部"])
        idx = max(0, min(getattr(self, "my_tab", 0), len(tabs) - 1))
        self.my_tab = idx
        active = tabs[idx]
        all_items = getattr(self, "_my_all_items", [])
        if active == "全部":
            self.items = list(all_items)
        else:
            self.items = [it for it in all_items if (it.get("category") or "其他") == active]
        self.sel = 0
        self.view = 0
        self.dirty = True

    def _my_tab_layout(self):
        """可见的类目 Tab：[(下标, x, 宽)]，以及左右是否还有更多；当前 Tab 一定可见。"""
        tabs = getattr(self, "my_tabs", ["全部"])
        cur = max(0, min(getattr(self, "my_tab", 0), len(tabs) - 1))
        widths = [max(28, int(font(9, i == cur).getlength(tr(t))) + 10) for i, t in enumerate(tabs)]
        left, right, gap = 6, W - 6, 4

        def fits(first, last):
            room = right - left - (8 if first > 0 else 0) - (8 if last < len(tabs) - 1 else 0)
            return sum(widths[first:last + 1]) + gap * (last - first) <= room

        first = 0
        while first < cur and not fits(first, cur):
            first += 1
        last = cur
        while last + 1 < len(tabs) and fits(first, last + 1):
            last += 1
        x = left + (8 if first > 0 else 0)
        shown = []
        for i in range(first, last + 1):
            # 单个 Tab 本身超宽时截到可用宽度
            w = min(widths[i], right - (8 if last < len(tabs) - 1 else 0) - x)
            shown.append((i, x, w))
            x += w + gap
        return shown, first > 0, last < len(tabs) - 1

    def _my_switch_tab(self, delta):
        tabs = getattr(self, "my_tabs", ["全部"])
        if len(tabs) <= 1:
            return
        self.my_tab = (getattr(self, "my_tab", 0) + delta) % len(tabs)
        self._my_apply_tab()

    def _send_single(self, name):
        """一键直发快捷单键波形，不用进九宫格面板。"""
        freq, timings = irlearn.get_single(name)
        if not timings:
            self.toast_show("该单键没有有效波形", DANGER, 1.8)
            return
        self._add_sending(1)

        def runner():
            try:
                with self.send_lock:
                    irlearn.play(freq=freq, timings=timings)
                self.toast = (tr("已发送 %s") % name[:16], time.time() + 1.6, ACCENT)
            except Exception as exc:  # noqa: BLE001
                self.toast = (tr("发送失败: %s") % str(exc)[:36], time.time() + 2.6, DANGER)
            finally:
                self._add_sending(-1)

        threading.Thread(target=runner, daemon=True).start()

    def _delete_my_remote(self):
        """我的遥控器页 8 号键：统一删除在线收藏、自学遥控器或快捷单键（3 秒二次确认）。"""
        cur = self.items[self.sel] if self.items and self.sel < len(self.items) else None
        if not cur:
            return
        kind = cur.get("kind")
        if kind == "learned":
            self._delete_learned()
            return
        if kind == "single":
            sname = cur["data"]
            now = time.time()
            ask_key = "single:" + str(sname)
            if getattr(self, "_del_ask", None) != ask_key or now > getattr(self, "_del_at", 0):
                self._del_ask = ask_key
                self._del_at = now + 3.0
                self.toast_show(tr("再按一次 8 删除单键「%s」") % sname[:14], DANGER, 3.0)
                return
            self._del_ask = None
            if irlearn.delete_single(sname):
                self.toast_show(tr("已删除「%s」") % sname[:14], FG, 2.0)
                self.open_my_learned(keep_tab=True)
            return
        if kind != "saved_model":
            return
        mid = cur["data"]["id"]
        label = cur.get("label") or mid
        now = time.time()
        ask_key = "saved:" + str(mid)
        if getattr(self, "_del_ask", None) != ask_key or now > getattr(self, "_del_at", 0):
            self._del_ask = ask_key
            self._del_at = now + 3.0
            self.toast_show(tr("再按一次 8 删除「%s」") % label[:16], DANGER, 3.0)
            return
        self._del_ask = None
        if self.delete_favorite(mid):
            self.toast_show(tr("已删除「%s」") % label[:16], FG, 2.0)
            self.open_my_learned(keep_tab=True)
            self.sel = min(self.sel, max(0, len(self.items) - 1))
            self.dirty = True

    def _cur_learned(self):
        cur = self.items[self.sel] if self.items and self.sel < len(self.items) else None
        return cur.get("data") if cur and cur.get("kind") == "learned" else None

    def open_learned(self, name):
        """打开一套自学遥控器：按键名直接发录下来的波形。"""
        try:
            keys = irlearn.remote_keys(name)
        except Exception:
            keys = []
        if not keys:
            self.toast_show("这套还没录到键", DIM, 1.8)
            return
        self._remote_origin = self.screen if self.screen in ("mylearned", "groups") else "types"
        self.learned_remote = name
        self._learned_keys = dict(keys)
        self._learned_freq = irlearn.remote_freq(name) or 38000
        self.ac = None
        self.model = None
        _have = [k for k, _ in keys]
        _cat = None
        _meta = {}
        try:
            _meta = irlearn.remote_meta(name) or {}
            _cat = _meta.get("type") or None
            # 导入的遥控器只显示文件里真有的键
            _plan = [] if _meta.get("imported") else list(irlearn.keys_for(_cat or ""))
        except Exception:
            _plan = []
        _all = list(_have)
        for _k in _plan:
            if _k not in _all:
                _all.append(_k)
        self._learned_imported = bool(_meta.get("imported"))
        self._learned_freqs = dict(_meta.get("freqs") or {})
        self._learned_alt = dict(_meta.get("alt") or {})
        self.category = _cat
        self.remote_keys_all = list(_all)
        self.layout_mode, self.footer_slots, self.ir_keys = prepare_remote_view(
            _all, category=_cat, footer_names=_have
        )
        if _meta.get("imported"):
            # 频道键、重复功能键默认不进网格；导入的键必须都能按到
            self.footer_slots = [(lbl if key else "", key) for lbl, key in self.footer_slots]
            shown = set(self.ir_keys) | {key for _lbl, key in self.footer_slots}
            self.ir_keys = list(self.ir_keys) + [k for k in _have if k not in shown]
        self.grid_sel = default_grid_selection(self.ir_keys, mode=self.layout_mode)
        _lbl = dict(keys)
        self.group = {"kind": "learned", "keysetids": list(range(len(_all))),
                      "name": name, "labels": {k: _lbl.get(k) or [] for k in _all}}
        self.items = []
        self.go("remote")

    def _send_learned(self, name):
        timings = self._learned_keys.get(name)
        if not timings:
            self.toast_show(tr("这套没录「%s」") % name, DIM, 1.4)
            return
        freq = getattr(self, "_learned_freqs", {}).get(name) or self._learned_freq or 38000
        alternate = getattr(self, "_learned_alt", {}).get(name)
        if alternate:
            # RC5/RC6 每次按键翻转 toggle 位，否则电器会把连按当成一直按住
            self._learned_toggle = not getattr(self, "_learned_toggle", False)
            if self._learned_toggle:
                timings = alternate
        label = ir_label(name)
        self._add_sending(1)

        def runner():
            try:
                # 与在线码共用一把锁：快速连按时串行写入，不并发写 /dev/lirc0。
                with self.send_lock:
                    irlearn.play(freq, timings)
                self.toast = (tr("已发送 %s · %d 段") % (label, len(timings)),
                              time.time() + 1.6, ACCENT)
            except Exception as exc:  # noqa: BLE001
                self.toast = (tr("发送失败: %s") % str(exc)[:42], time.time() + 3.0, DANGER)
            finally:
                self._add_sending(-1)

        threading.Thread(target=runner, daemon=True).start()

    def _delete_learned(self):
        """只删自学方案：第一次按提示，3 秒内再按才真删。"""
        name = self._cur_learned()
        if not name:
            return
        now = time.time()
        if getattr(self, "_del_ask", None) != name or now > getattr(self, "_del_at", 0):
            self._del_ask = name
            self._del_at = now + 3.0
            self.toast_show(tr("再按一次 8 删除「%s」") % name[:16], DANGER, 3.0)
            return
        self._del_ask = None
        if irlearn.delete_remote(name):
            self.toast_show(tr("已删除「%s」") % name[:16], FG, 2.0)
            if self.screen == "mylearned":
                self.open_my_learned()
            else:
                self.items = self._group_items()
            self.sel = min(self.sel, max(0, len(self.items) - 1))
            self.dirty = True

    MATCH_MIN = 0.55          # 低于这个相似度就不列，避免瞎猜

    @staticmethod
    def _score_groups(timings, groups, brand_info=None):
        """把录到的波形和一组方案的电源码比对，返回 [(pct, idx, group, brand_info, groups), ...]。"""
        out = []
        for i, g in enumerate(groups or []):
            if g.get("kind") != "pulse" or not g.get("power"):
                continue
            try:
                ref = miir.decrypt_pattern(g["power"])
                sc = irlearn.frame_score(timings, ref)
            except Exception:
                continue
            if sc >= App.MATCH_MIN:
                out.append((round(sc * 100), i, g, brand_info, groups))
        return out

    def start_automatch(self):
        """品牌内听码匹配：听一下原遥控器电源键，和当前品牌方案逐套比对。"""
        if not self.groups:
            if self.device:
                self.start_category_automatch(self.device)
                return
            self.toast_show("先在这个品牌下读取方案", DIM, 1.8)
            return
        self.match = {"stage": "listen", "cands": [], "err": None, "sel": 0,
                      "view": 0, "mode": "brand", "timings": None, "desc": "",
                      "remain": None}
        self.go("match")
        stop_event = threading.Event()
        self.job.start("match", "按键识码",
                       lambda: self._match_worker(stop_event),
                       stop_event=stop_event)

    def start_category_automatch(self, device):
        """类目级听码匹配：先按一次原遥控器，优先秒扫该类目本地缓存，未命中再选品牌或转学习。"""
        self.device = device
        self.category = device.get("name")
        self.brand = None
        self.groups = []
        self.match = {"stage": "listen", "cands": [], "err": None, "sel": 0,
                      "view": 0, "mode": "category", "timings": None, "desc": "",
                      "remain": None}
        self.go("match")
        stop_event = threading.Event()
        self.job.start("match", "按键识码",
                       lambda: self._match_cat_worker(device, stop_event),
                       stop_event=stop_event)

    def _match_tick_in(self, remain):
        mt = getattr(self, "match", None)
        if mt is None or mt.get("stage") not in ("listen", "refine_listen"):
            return
        sec = max(0, int(remain + 0.99))
        if mt.get("remain") != sec:
            mt["remain"] = sec
            self.dirty = True

    def _match_worker(self, stop_event=None):
        """后台：抓一帧 + 逐套比对当前品牌电源码。"""
        frame = irlearn.capture(14.0, stop_event=stop_event, on_tick=self._match_tick_in)
        if stop_event is not None and stop_event.is_set():
            return {"err": None, "cands": [], "cancelled": True}
        if not frame:
            return {"err": "没收到信号 · 再按一下", "cands": []}
        t = irlearn.to_timings(frame)
        desc = irlearn.describe(t)
        cands = self._score_groups(t, self.groups, self.brand)
        cands.sort(key=lambda x: -x[0])
        err = None if cands else "当前品牌码库里没有相同波形"
        return {"err": err, "cands": cands[:8], "desc": desc, "timings": t}

    def _match_cat_worker(self, device, stop_event=None):
        """后台：抓一帧，先秒扫当前类目已缓存的全部品牌；未命中返回 need_brand=True 保留波形。"""
        frame = irlearn.capture(14.0, stop_event=stop_event, on_tick=self._match_tick_in)
        if stop_event is not None and stop_event.is_set():
            return {"err": None, "cands": [], "cancelled": True}
        if not frame:
            return {"err": "没收到信号 · 再按一下", "cands": []}
        t = irlearn.to_timings(frame)
        desc = irlearn.describe(t)
        devid = device["deviceid"]
        brand_names = {}
        try:
            for b in miir.brands(devid):
                brand_names[str(b.get("brandid"))] = b
        except Exception:
            pass
        cands = []
        for bid, groups in miir.cached_brand_trees(devid):
            binfo = brand_names.get(str(bid)) or {"brandid": bid, "name": "品牌%s" % bid}
            cands.extend(self._score_groups(t, groups, binfo))
        cands.sort(key=lambda x: -x[0])
        if cands:
            return {"err": None, "cands": cands[:8], "desc": desc, "timings": t}
        return {"err": None, "cands": [], "desc": desc, "timings": t, "need_brand": True}

    def _match_scan_hot(self):
        """用已录下的波形，自动在线拉取当前类目热门前 5 品牌并比对（无需重按遥控器）。"""
        mt = getattr(self, "match", None) or {}
        timings = mt.get("timings")
        dev = self.device
        if not timings or not dev:
            return
        mt["stage"] = "scanning"
        mt["scan_label"] = "正在比对热门前 5 品牌…"
        self.go("match")

        def worker():
            devid = dev["deviceid"]
            all_brands = miir.brands(devid)
            hot_kw = HOT_BRANDS.get(dev.get("name") or "", [])
            picked = []
            seen = set()
            for kw in hot_kw:
                for b in all_brands:
                    bn = str(b.get("name") or "")
                    if id(b) not in seen and (bn == kw or bn.startswith(kw)):
                        picked.append(b)
                        seen.add(id(b))
                        break
                if len(picked) >= 5:
                    break
            if not picked:
                picked = all_brands[:5]
            cands = []
            for b in picked:
                try:
                    tree = miir.brand_tree(devid, b["brandid"])
                    cands.extend(self._score_groups_deep(timings, tree.get("groups") or [], b, limit=4))
                except Exception:
                    continue
            cands.sort(key=lambda x: -x[0])
            if cands:
                return {"err": None, "cands": cands[:8], "desc": mt.get("desc", ""),
                        "timings": timings}
            return {"err": "热门品牌里没找到匹配波形", "cands": [], "desc": mt.get("desc", ""),
                    "timings": timings, "need_brand": True}

        self.job.start("match", "比对热门品牌", worker)

    def _match_compare_brand(self, brand):
        """用已录下的波形，拉取用户指定的品牌方案树并比对（无需重按遥控器）。"""
        mt = getattr(self, "match", None) or {}
        timings = mt.get("timings")
        dev = self.device
        if not timings or not dev:
            self.open_groups(brand)
            return
        self.brand = brand
        mt["stage"] = "scanning"
        mt["scan_label"] = tr("正在比对 %s…") % brand["name"]
        self.go("match")

        def worker():
            tree = miir.brand_tree(dev["deviceid"], brand["brandid"])
            groups = tree.get("groups") or []
            cands = self._score_groups_deep(timings, groups, brand, limit=8)
            cands.sort(key=lambda x: -x[0])
            if cands:
                return {"err": None, "cands": cands[:8], "desc": mt.get("desc", ""),
                        "timings": timings}
            return {"err": tr("%s 里没找到相同波形") % brand["name"], "cands": [],
                    "desc": mt.get("desc", ""), "timings": timings, "need_brand": True}

        self.job.start("match", "比对品牌", worker)

    def _match_done(self, result):
        mt = getattr(self, "match", None)
        if mt is None:
            return
        if not isinstance(result, dict):
            return                      # 结果被别的任务串了，直接忽略，别崩
        if result.get("cancelled"):
            return
        mt["cands"] = result.get("cands") or []
        mt["err"] = result.get("err")
        mt["desc"] = result.get("desc") or mt.get("desc") or ""
        if result.get("timings"):
            mt["timings"] = result["timings"]
        mt["sel"] = 0
        mt["view"] = 0
        self.dirty = True
        if not mt["cands"] and mt.get("timings") and (
                result.get("need_brand") or mt.get("mode") == "category"):
            self.match_next_sel = 0
            self.go("match_next")
            if mt["err"]:
                self.toast_show(mt["err"], DANGER, 2.6)
            return
        mt["stage"] = "list"
        if mt["err"]:
            self.toast_show(mt["err"], DANGER, 3.0)

    def _score_groups_deep(self, timings, groups, brand_info=None, limit=8):
        """比对电源码：优先用 tree 自带 power；若为无 power 的 others 品类则拉取前 limit 套电源码比对。"""
        out = self._score_groups(timings, groups, brand_info)
        if out:
            return out
        has_embedded = any(g.get("kind") == "pulse" and g.get("power") for g in (groups or []))
        if has_embedded:
            return out
        checked = 0
        for i, g in enumerate(groups or []):
            if checked >= limit:
                break
            if g.get("kind") != "pulse":
                continue
            kids = g.get("keysetids") or []
            if not kids:
                continue
            checked += 1
            try:
                data, vendor = self._fetch_remote(kids[0])
                if not data or is_state_table(data):
                    continue
                keys = data.get("keys") or {}
                pkey = _match_key_in_dict(keys, ("power", "power_off", "poweron", "on", "电源"))
                if not pkey:
                    continue
                _freq, ref = miir.timing(kids[0], pkey, vendor)
                sc = irlearn.frame_score(timings, ref)
                if sc >= App.MATCH_MIN:
                    enriched = dict(g)
                    enriched["vendor"] = vendor
                    out.append((round(sc * 100), i, enriched, brand_info, groups))
            except Exception:
                continue
        return out

    def _start_match_refine(self, group):
        """听码命中多套方案组后，进入「再按原遥控器区分键」二轮精筛。"""
        kids = list(group.get("keysetids") or [])
        if len(kids) <= 1:
            self._auto_save_next = True
            self.open_pair(group, test=False)
            return
        self.match = {
            "stage": "refine_load",
            "mode": "refine",
            "group": group,
            "candidates": [],
            "tested_keys": set(),
            "cur_key": None,
            "buckets": [],
            "remain": None,
            "err": None,
            "cands": [],
        }
        self.go("match")
        self.job.start("match_refine_load", "准备二轮精筛",
                       lambda: self._wizard_load_refine(group))

    def _match_refine_loaded(self, res):
        mt = getattr(self, "match", None)
        if mt is None or mt.get("stage") != "refine_load":
            return
        cands = res.get("cands") or res.get("candidates") or []
        group = res.get("group") or mt.get("group")
        if len(cands) <= 1 or len(cands) < len((group or {}).get("keysetids") or []):
            self._wizard_verify(cands, group)
            return
        mt["candidates"] = cands
        mt["tested_keys"] = set()
        self._match_refine_next_key(mt)

    def _match_refine_next_key(self, mt):
        cands = mt.get("candidates") or []
        group = mt.get("group")
        if len(cands) == 1:
            self.match = None
            self._wizard_finish_candidate(cands[0], group)
            return
        cat = self._category_name()
        key_name, buckets = pick_distinguishing_key(
            cands, category=cat, tested_keys=mt.get("tested_keys") or set()
        )
        if not key_name or len(buckets) < 2:
            self._wizard_verify(cands, group)
            return
        mt["stage"] = "refine_listen"
        mt["cur_key"] = key_name
        mt["buckets"] = buckets
        mt["remain"] = None
        mt["err"] = None
        self.dirty = True
        stop_event = threading.Event()

        def worker():
            frame = irlearn.capture(14.0, stop_event=stop_event, on_tick=self._match_tick_in)
            if stop_event.is_set():
                return {"cancelled": True}
            if not frame:
                return {"err": "没听到按键 · 按 4 重听或 5 改发射测"}
            return {"timings": irlearn.to_timings(frame)}

        self.job.start("match_refine_listen", "听区分键", worker, stop_event=stop_event)

    def _match_refine_heard(self, res):
        mt = getattr(self, "match", None)
        if mt is None or mt.get("stage") != "refine_listen":
            return
        if res.get("cancelled"):
            return
        timings = res.get("timings")
        if not timings:
            mt["err"] = res.get("err") or "没听到信号"
            self.dirty = True
            return
        buckets = mt.get("buckets") or []
        cur_key = mt.get("cur_key")
        best_sc, best_bucket = -1.0, None
        for b in buckets:
            try:
                ref = b.get("timings")
                sc = irlearn.frame_score(timings, ref) if ref else -1.0
            except Exception:
                sc = -1.0
            if sc > best_sc:
                best_sc = sc
                best_bucket = b
            elif sc == best_sc:
                best_bucket = None  # 同分保留所有候选，继续验证
        mt.setdefault("tested_keys", set()).add(cur_key)
        if best_bucket is not None and best_sc >= App.MATCH_MIN:
            mt["candidates"] = list(best_bucket.get("cands") or [])
            self.toast_show(tr("命中「%s」· 剩 %d 套") % (ir_label(cur_key), len(mt["candidates"])), ACCENT, 1.8)
        else:
            self.toast_show(tr("「%s」波形未区分 · 换下一个键") % ir_label(cur_key), DIM, 1.8)
        self._match_refine_next_key(mt)

    def _match_refine_to_emit(self):
        """原遥控器按键失灵时，一键把剩余候选无缝转入智能配对的「发射精筛」。"""
        mt = getattr(self, "match", None)
        if not mt or not mt.get("candidates"):
            return
        self.job.cancel()
        cands = list(mt["candidates"])
        group = mt.get("group")
        tested = set(mt.get("tested_keys") or set())
        self.match = None
        self.autotest = {
            "stage": "refine",
            "groups": self.groups or ([group] if group else []),
            "i": 0,
            "matched_group": group,
            "candidates": cands,
            "tested_keys": tested,
            "cur_key": None,
            "buckets": [],
            "bucket_idx": 0,
            "sent": 0,
            "err": None,
            "history": [],
        }
        self.go("autotest")
        self._wizard_advance_refine_key(self.autotest)

    def _match_pick(self):
        mt = getattr(self, "match", None)
        if mt is None or not mt.get("cands"):
            return
        entry = mt["cands"][mt.get("sel") or 0]
        if len(entry) >= 5:
            _score, _idx, group, binfo, groups = entry
            if binfo:
                self.brand = binfo
            if groups:
                self.groups = groups
        else:
            _score, idx = entry
            group = self.groups[idx]
        if group.get("kind") != "state" and len(group.get("keysetids") or []) > 1:
            self._start_match_refine(group)
            return
        self.match = None
        self._auto_save_next = True
        self.open_pair(group, test=False)

    def _match_key(self, name):
        mt = getattr(self, "match", None)
        if mt is None:
            self.open_home()
            return
        if name in ("ESC", "8"):
            self.job.cancel()
            mode = mt.get("mode")
            self.match = None
            if mode == "brand" and self.groups:
                self.items = self._group_items()
                self.go("groups")
            else:
                self.open_home()
            return
        if mt.get("stage") == "refine_listen":
            if name in ("4", "SPACE"):
                self.job.cancel()
                self._match_refine_next_key(mt)
            elif name == "5":
                self._match_refine_to_emit()
            elif name in ("6", "ENTER"):
                self.job.cancel()
                self._wizard_verify(mt.get("candidates") or [], mt.get("group"))
            return
        if mt.get("stage") in ("listen", "scanning", "refine_load"):
            if mt.get("stage") == "listen" and name in ("4", "SPACE"):
                if mt.get("mode") == "category" and self.device:
                    self.start_category_automatch(self.device)
                else:
                    self.start_automatch()
            return
        rows = 5
        if name in ("UP", "F"):
            if mt["cands"]:
                mt["sel"] = (mt["sel"] - 1) % len(mt["cands"])
                if mt["sel"] < mt.get("view", 0):
                    mt["view"] = mt["sel"]
                elif mt["sel"] >= mt.get("view", 0) + rows:
                    mt["view"] = mt["sel"] - rows + 1
        elif name in ("DOWN", "X"):
            if mt["cands"]:
                mt["sel"] = (mt["sel"] + 1) % len(mt["cands"])
                if mt["sel"] < mt.get("view", 0):
                    mt["view"] = mt["sel"]
                elif mt["sel"] >= mt.get("view", 0) + rows:
                    mt["view"] = mt["sel"] - rows + 1
        elif name in ("ENTER", "6"):
            self._match_pick()
            return
        elif name in ("4", "SPACE"):
            if mt.get("mode") == "category" and self.device:
                self.start_category_automatch(self.device)
            else:
                self.start_automatch()
            return
        self.dirty = True

    def _match_next_key(self, name, value=1):
        if value == 2 and name not in ("4", "5", "UP", "DOWN", "F", "X", "W", "S"):
            return
        mt = getattr(self, "match", None) or {}
        if name in ("ESC", "7"):
            self.match = None
            self.open_home()
            return
        if name in ("8", "SPACE"):
            if self.device:
                self.start_category_automatch(self.device)
            return
        if name in ("4", "UP", "F", "W"):
            self.match_next_sel = max(0, self.match_next_sel - 1)
            self.dirty = True
            return
        if name in ("5", "DOWN", "X", "S"):
            self.match_next_sel = min(3, self.match_next_sel + 1)
            self.dirty = True
            return
        if name in ("6", "ENTER"):
            if self.match_next_sel == 0:
                self._match_scan_hot()
            elif self.match_next_sel == 1:
                if self.device:
                    self._match_pick_brand = True
                    self.open_brands(self.device)
            elif self.match_next_sel == 3:
                self.open_flipper_match(mt.get("timings"), origin="match_next")
            else:
                dev_name = (self.device or {}).get("name") or "电视"
                pre = mt.get("timings")
                self.start_learn(dev_name, pre_power=pre)

    def _draw_match(self, d):
        mt = getattr(self, "match", None) or {}
        cands = mt.get("cands") or []
        dev_name = (self.device or {}).get("name") or ""
        title = (tr("按键识码 · %s") % dev_name) if dev_name else "按键识码"
        if mt.get("stage") == "listen":
            rem = mt.get("remain")
            right = (tr("%d 秒") % rem) if rem is not None else "等待信号"
        elif mt.get("stage") in ("scanning", "refine_load"):
            right = "比对中…"
        elif mt.get("stage") == "refine_listen":
            right = tr("剩 %d 套") % len(mt.get("candidates") or [])
        else:
            right = (tr("%d 个像") % len(cands)) if cands else ""
        self._header(d, title, right)
        if mt.get("stage") == "refine_load":
            self._center_text(d, "电源已匹配 · 正在分析区分键…", ACCENT, y=68)
            self._center_text(d, "马上只需再按原遥控器 1~2 个键", DIM, y=92)
            self._footer(d, ["", "", "", "", "返回"])
        elif mt.get("stage") == "refine_listen":
            klabel = ir_label(mt.get("cur_key") or "ok")
            rem = mt.get("remain")
            self._center_text(d, tr("再按原遥控器【%s】键") % klabel, ACCENT, y=46)
            sub_msg = (tr("等待信号 %d 秒…") % rem) if rem is not None else "对准红外接收窗按一下"
            self._center_text(d, mt.get("err") or sub_msg, DANGER if mt.get("err") else FG, y=72)
            self._center_text(d, "该键失灵？按 5 改用发射测试精筛", DIM, y=98)
            self._footer(d, ["重听", "改发射测", "手动测", "", "返回"])
        elif mt.get("stage") == "listen":
            cx, cy = W // 2, 48
            d.arc((cx - 22, cy - 22, cx + 22, cy + 22), 210, 330, fill="#243a4d", width=2)
            d.arc((cx - 14, cy - 14, cx + 14, cy + 14), 210, 330, fill=ACCENT, width=2)
            d.ellipse((cx - 5, cy - 2, cx + 5, cy + 8), fill=ACCENT)
            self._center_text(d, "对准 Zero 按一下「电源」", FG, y=74)
            self._center_text(d, "优先秒扫本地缓存 · 只需按一次", ACCENT_TXT, y=95)
            self._center_text(d, "未命中可继续选品牌或转学习", DIM, y=113)
            self._footer(d, ["重听", "", "", "", "返回"])
        elif mt.get("stage") == "scanning":
            self._center_text(d, mt.get("scan_label") or "正在比对码库…", ACCENT, y=68)
            self._center_text(d, "使用刚才录好的波形，无需重按", DIM, y=92)
            self._footer(d, ["", "", "", "", "返回"])
        elif not cands:
            self._center_text(d, mt.get("err") or "没有匹配", DANGER, y=52)
            self._center_text(d, "按 4 重听，或返回改用自动试码/学习", DIM, y=76)
            self._footer(d, ["重听", "", "", "", "返回"])
        else:
            sel = mt.get("sel") or 0
            for pos, y, row_h in zoom_rows(len(cands), sel, 26, 126, 20, ZOOM_ROW_H + 2):
                entry = cands[pos]
                big = pos == sel
                if big:
                    d.rounded_rectangle((4, y, W - 4, y + row_h - 2),
                                        radius=4, fill=ACCENT)
                    fill = SEL_TXT
                else:
                    fill = FG
                if len(entry) >= 5:
                    score, idx, g, binfo, _gs = entry
                    bname = (binfo or {}).get("name") or ""
                    label = (tr("%s · 方案 %d") % (bname, idx + 1)) if bname else (tr("方案 %d") % (idx + 1))
                else:
                    score, idx = entry
                    g = self.groups[idx]
                    label = tr("方案 %d") % (idx + 1)
                sub = "状态型" if g.get("kind") == "state" else tr("%d 码") % len(g["keysetids"])
                face = fit_font(ZOOM_FONT - 1, True, label, 180, 11) if big else font(11, True)
                d.text((10, y + row_h // 2 - 1), clip(face, label, 180),
                       font=face, fill=fill, anchor="lm")
                d.text((W - 10, y + row_h // 2 - 1), "%d%%" % score,
                       font=font(12 if big else 10, big), fill=fill, anchor="rm")
                d.text((W - 52, y + row_h // 2 - 1), sub, font=font(9 if big else 8),
                       fill=fill, anchor="rm")
            self._footer(d, ["重听", "", "装载", "", "返回"])
        self._toast_bar(d)

    def _draw_match_next(self, d):
        mt = getattr(self, "match", None) or {}
        dev_name = (self.device or {}).get("name") or ""
        t = mt.get("timings") or []
        self._header(d, (tr("按键识码 · %s") % dev_name) if dev_name else "按键识码",
                     tr("已收 %d 段") % len(t))
        d.rounded_rectangle((6, 24, W - 6, 44), radius=4, fill=ACCENT_SOFT, outline="#55321e")
        d.text((12, 34), "本地缓存未命中 · 已保留波形（无需重按）",
               font=font(9), fill=ACCENT_TXT, anchor="lm")
        hot_names = "/".join(HOT_BRANDS.get(dev_name, [])[:4]) or "热门品牌"
        opts = [
            ("bolt", tr("扫%s热门前 5 品牌") % (dev_name or ""), hot_names),
            ("wave", "选指定品牌在线比对", "支持拼音首字母秒搜"),
            ("rec", "改用「学习遥控器」", "直接带入刚录的电源键"),
            ("star", "Flipper 数据库", "离线 · 多按几个键识别"),
        ]
        top, row_h = 47, 19
        for idx, (icon, title, sub) in enumerate(opts):
            y = top + idx * row_h
            sel = (idx == self.match_next_sel)
            if sel:
                d.rounded_rectangle((6, y, W - 6, y + row_h - 3), radius=4, fill=ACCENT)
                fg, sc, ic = SEL_TXT, "#4a2510", SEL_TXT
            else:
                d.rounded_rectangle((6, y, W - 6, y + row_h - 3), radius=4,
                                    fill=CARD, outline=CARD_BORDER)
                fg, sc, ic = FG, DIM, ACCENT_TXT
            self._draw_icon(d, icon, 18, int(y + (row_h - 3) / 2), ic)
            d.text((30, y + (row_h - 3) / 2), clip(font(11, sel), title, 155),
                   font=font(11, sel), fill=fg, anchor="lm")
            d.text((W - 12, y + (row_h - 3) / 2), clip(font(8), sub, 118),
                   font=font(8), fill=sc, anchor="rm")
        if not self._toast_active():
            d.text((8, 130), "Enter 执行 · 8 重听 · ESC 返回", font=font(9), fill=DIM, anchor="lm")
        self._footer(d, ["上", "下", "确定", "返回", "重听"])
        self._toast_bar(d)

    def _draw_autotest_fallback(self, d):
        bname = (self.brand or {}).get("name") or ""
        dname = (self.device or {}).get("name") or ""
        total = len(self.groups)
        self._header(d, tr("自动试码 · %s %s") % (bname, dname), "%d/%d" % (total, total))
        d.rounded_rectangle((6, 24, W - 6, 44), radius=4, fill="#2b141c", outline="#5a2433")
        d.text((12, 34), tr("%d 套方案都试过了，设备没反应") % total,
               font=font(9, True), fill=DANGER, anchor="lm")
        opts = [
            ("改用「按键识码」", "手头有原遥控器 · 找全套码"),
            ("改用「学习遥控器」", "直接录原遥控器按键"),
            ("手动挑方案 / 换品牌", tr("查看全部 %d 套方案") % total),
        ]
        top, row_h = 50, 24
        for idx, (title, sub) in enumerate(opts):
            y = top + idx * row_h
            sel = (idx == self.fallback_sel)
            if sel:
                d.rounded_rectangle((6, y, W - 6, y + row_h - 3), radius=4, fill=ACCENT)
                fg, sc = SEL_TXT, "#4a2510"
            else:
                d.rounded_rectangle((6, y, W - 6, y + row_h - 3), radius=4,
                                    fill=CARD, outline=CARD_BORDER)
                fg, sc = FG, DIM
            d.text((12, y + (row_h - 3) / 2), title, font=font(11, sel), fill=fg, anchor="lm")
            d.text((W - 12, y + (row_h - 3) / 2), sub, font=font(8), fill=sc, anchor="rm")
        if not self._toast_active():
            d.text((8, 130), tr("已保留类目「%s」· 不用重新选") % (dname or "当前"),
                   font=font(9), fill=DIM, anchor="lm")
        self._footer(d, ["上", "下", "确定", "返回", ""])
        self._toast_bar(d)

    def _draw_autotest(self, d):
        st = getattr(self, "autotest", None) or {}
        stage = st.get("stage") or "power"
        bname = (self.brand or {}).get("name") or ""
        dname = (self.device or {}).get("name") or ""
        head_title = (tr("配对 · %s %s") % (bname, dname)).strip()

        if stage in ("loading_power", "loading_refine"):
            self._header(d, head_title, "准备中…")
            msg = "正在整理电源码组…" if stage == "loading_power" else "电源已命中 · 正在分析验证键…"
            self._center_text(d, msg, ACCENT, y=68)
            self._center_text(d, "请稍候", DIM, y=92)
            self._footer(d, ["", "", "", "", "退出"])
            self._toast_bar(d)
            return

        if stage == "verify":
            idx = st["i"]
            btn_key = clip(font(13, True), ir_label(st["cur_key"]), 112)
            self._header(d, head_title, tr("待验证 %d/%d") % (idx + 1, len(st["candidates"])))
            sub_top = tr("方案 %s · 试发常用键，确认有响应再保存") % self._short_mid(st["candidates"][idx]["kid"])
            footer = ["换键", "试发", "保存", "无响应", "退出"]
            tip = "4 换按键 · TAB 换方案 · 8 退出不保存"
        elif stage == "refine":
            buckets = st.get("buckets") or []
            bidx = st.get("bucket_idx", 0)
            key_lbl = ir_label(st.get("cur_key") or "")
            right = "%s %d/%d" % (key_lbl, min(bidx + 1, len(buckets)), max(1, len(buckets)))
            self._header(d, head_title, right)
            sub_top = tr("电源已命中 · 剩 %d 套候选 · 测试「%s」") % (
                len(st.get("candidates") or []), key_lbl
            )
            btn_key = key_lbl
            footer = ["上一步", "发射", "有响应", "无响应", "手动测"]
            tip = "可重复试发 · 8 跳过精筛，手动选码表验证"
        else:
            groups = st.get("groups") or self.groups
            total = max(1, len(groups))
            idx = st.get("i", 0)
            n = min(idx + 1, total)
            cur_g = groups[idx] if idx < len(groups) else {}
            btn_key = ir_label(cur_g.get("power_key") or "power")
            if cur_g.get("kind") == "state":
                btn_key = "开机" if st.get("ac_toggle", 0) == 0 else "关机"
            right = "%s %d/%d" % (btn_key, n, total)
            self._header(d, head_title, right)
            sub_top = tr("对准设备，按 Enter / 5 测试「%s」") % btn_key
            footer = ["上一步", "发射", "有响应", "无响应", "退出"]
            tip = "设备若被唤醒/关机，可再按 5 确认 · 再选有/无响应"

        d.text((W // 2, 34), clip(font(10), sub_top, 304), font=font(10), fill=DIM, anchor="mm")

        # 居中醒目发射按钮（手机同款：按一下发一下，绝不自动跳走）
        sent = int(st.get("sent") or 0)
        firing = bool(st.get("firing"))
        if not self._wizard_can_answer(st):
            footer[2:4] = ["", ""]
        if firing:
            footer[:2] = ["", ""]
            if stage == "refine":
                footer[4] = ""
        bx0, by0, bx1, by1 = 42, 48, W - 42, 84
        if firing:
            d.rounded_rectangle((bx0, by0, bx1, by1), radius=8, fill=ACCENT)
            d.text((W // 2, 66), tr("正在发射「%s」…") % btn_key, font=font(13, True),
                   fill=SEL_TXT, anchor="mm")
        elif sent > 0:
            d.rounded_rectangle((bx0, by0, bx1, by1), radius=8, fill=ACCENT_SOFT, outline=ACCENT)
            if stage == "power" and cur_g.get("kind") == "state":
                action = "开机" if st["ac_toggle"] else "关机"
                sent_text = tr("已发「%s」· 再按发「%s」") % (action, btn_key)
            else:
                sent_text = tr("已发「%s」(%d次) · 再按重发") % (btn_key, sent)
            d.text((W // 2, 66), clip(font(12, True), sent_text, W - 96),
                   font=font(12, True), fill=ACCENT_TXT, anchor="mm")
        else:
            d.rounded_rectangle((bx0, by0, bx1, by1), radius=8, fill=ACCENT)
            d.text((W // 2, 66), tr("按 Enter / 5 发射「%s」") % btn_key,
                   font=font(13, True), fill=SEL_TXT, anchor="mm")

        if st.get("err"):
            d.text((W // 2, 100), clip(font(10), st["err"], 296), font=font(10),
                   fill=DANGER, anchor="mm")
        elif self._wizard_can_answer(st):
            hint = "有响应按 6 保存 · 7 无响应" if stage == "verify" else "设备有响应吗？  6 有响应  ·  7 无响应"
            d.text((W // 2, 100), hint,
                   font=font(11, True), fill=FG, anchor="mm")
        else:
            d.text((W // 2, 100), "不会自动跳走，等你按完看清再选",
                   font=font(10), fill=FG, anchor="mm")

        if not self._toast_active():
            d.text((W // 2, 120), clip(font(9), tip, 304), font=font(9), fill=DIM, anchor="mm")
        self._footer(d, footer)
        self._toast_bar(d)

    def _draw_list(self, d):
        type_titles = {
            "autotest": "智能配对 · 选类目",
            "automatch": "按键识码 · 选类目",
            "manual": "选择设备类目",
        }
        titles = {
            "types": type_titles.get(getattr(self, "flow", "manual"), "选择设备类目"),
            "mylearned": "我的遥控器",
            "learntypes": "学习 · 选类目",
            "import": "导入",
            "brands": "选择品牌",
            "groups": "选择方案",
        }
        right = ""
        if self.job.running:
            right = tr(self.job.label) + "." * (int(time.time() * 3) % 4)
        elif self.items:
            right = "%d/%d" % (min(self.sel + 1, len(self.items)), len(self.items))
        title = titles.get(self.screen, "")
        if self.screen == "brands" and self.device:
            title = "%s · %s" % (title, self.device["name"])
        elif self.screen == "groups" and self.brand:
            title = "%s · %s" % (title, self.brand["name"])
        elif self.screen == "import":
            title = "%s · %s" % (tr(title), os.path.basename(self._import_path) or "/")
        if self.screen == "brands" and self.query:
            title = tr("筛选：%s · %s") % (self.query.upper(), (self.device or {}).get("name") or "")
        self._header(d, title, right, ACCENT if self.query and self.screen == "brands" else FG)

        rows, top = 6, 24
        if self.screen == "mylearned":
            rows, top = 5, 41
            tabs = getattr(self, "my_tabs", ["全部"])
            cur_tab = getattr(self, "my_tab", 0)
            shown, more_left, more_right = self._my_tab_layout()
            for ti, tx, tw in shown:
                active = (ti == cur_tab)
                d.rounded_rectangle((tx, 23, tx + tw, 38), radius=3,
                                    fill=ACCENT if active else CARD,
                                    outline=ACCENT if active else CARD_BORDER)
                d.text((tx + tw // 2, 30), tabs[ti], font=font(9, active),
                       fill=SEL_TXT if active else DIM, anchor="mm")
            if more_left:
                d.text((3, 30), "‹", font=font(10, True), fill=DIM, anchor="lm")
            if more_right:
                d.text((W - 3, 30), "›", font=font(10, True), fill=DIM, anchor="rm")
        elif self.screen == "types":
            rows, top = 5, 41
            tq = getattr(self, "type_query", "")
            d.rounded_rectangle((6, 23, W - 6, 38), radius=4, fill=CARD,
                                outline=ACCENT if tq else CARD_BORDER)
            if tq:
                d.text((12, 30), tr("搜：%s_") % tq.upper(), font=font(10, True),
                       fill=ACCENT, anchor="lm")
                d.text((W - 12, 30), tr("%d 项") % len(self.items), font=font(8),
                       fill=DIM, anchor="rm")
            else:
                d.text((12, 30), "搜品牌或类目…（直接打字，如 tcl / kt）",
                       font=font(9), fill=DIM, anchor="lm")
        if not self.items:
            if self.job.running:
                self._center_text(d, tr(self.job.label) + "…")
            elif self.error:
                self._center_text(d, self._error_headline(), DANGER, 74)
                self._center_text(d, self._error_hint(), DIM, 94)
            elif self.screen == "brands" and self.searching and self.query:
                self._center_text(d, tr("没有匹配「%s」的品牌") % self.query, DANGER, 76)
                self._center_text(d, "退格删字 · 返回键退出搜索", DIM, 96)
            else:
                self._center_text(d, "码库里没有可用方案" if self.screen == "groups"
                                  else "没有内容")
            self._footer(d, self._footer_labels())
            self._toast_bar(d)
            return

        row_h = 17
        layout = zoom_rows(len(self.items), self.sel, top, top + rows * row_h, row_h, ZOOM_ROW_H)
        right = W - 6 if len(self.items) > len(layout) else W - 4     # 留出滚动条
        for pos, y, h in layout:
            item = self.items[pos]
            selected = pos == self.sel
            mid = y + h / 2
            size, chip_w, chip_size = (ZOOM_FONT, 32, 9) if selected else (12, 26, 8)
            if selected:
                d.rounded_rectangle((4, y, right, y + h - 1), radius=4, fill=ACCENT)
                color, sub_color = SEL_TXT, "#5a4433"
            else:
                color, sub_color = FG, DIM
            face = font(size, selected)
            label_x = 10
            if item.get("tag"):
                tag = item["tag"]
                if selected:
                    chip_fill, chip_txt = SEL_TXT, ACCENT
                elif tag in ("在线", "目录"):
                    chip_fill, chip_txt = CYAN_BG, CYAN
                elif tag in ("单键", "U盘"):
                    chip_fill, chip_txt = "#2e2212", "#ffb454"
                elif tag == "类目":
                    chip_fill, chip_txt = CYAN_BG, CYAN
                elif tag == "品牌":
                    chip_fill, chip_txt = "#2e2212", "#ffb454"
                else:
                    chip_fill, chip_txt = GREEN_BG, GREEN
                chip_h = 13 if not selected else 17
                d.rounded_rectangle((8, mid - chip_h / 2, 8 + chip_w, mid + chip_h / 2), radius=3, fill=chip_fill)
                d.text((8 + chip_w / 2, mid), i18n.tr_chip(tag), font=font(chip_size, True),
                       fill=chip_txt, anchor="mm")
                label_x = 14 + chip_w
            elif item.get("hot"):
                # 「热」小标：置顶的热门品牌，选中行用深底反白保证对比度
                chip_fill = SEL_TXT if selected else "#2a1d14"
                chip_txt = ACCENT if selected else "#ff9a6a"
                hot_w = 21 if selected else 17
                d.rounded_rectangle((8, mid - hot_w / 2 + 2, 8 + hot_w, mid + hot_w / 2 - 2), radius=3,
                                    fill=chip_fill)
                d.text((8 + hot_w / 2, mid), i18n.tr_chip("热"), font=font(chip_size), fill=chip_txt, anchor="mm")
                label_x = 13 + hot_w
            sub_size = 9                        # 只放大标题，副标题保持原样不被截断
            sub, sub_face, sub_w, label_w = item.get("sub"), font(sub_size), 66, 240 - label_x + 10
            if i18n.is_english():
                # English subtitles are longer: give them the room the label leaves
                sub_w = 110
                sub_face = fit_font(sub_size, False, sub or "", sub_w)
                label_w = W - 9 - label_x - (
                    int(min(sub_w, sub_face.getlength(tr(sub)))) + 6 if sub else 0)
                face = fit_font(size, selected, item["label"], label_w, 10)
            elif selected:
                # 放大的标题优先：副标题按需缩小，标题还放不下再逐级缩小
                label_w = W - 9 - label_x - (int(min(sub_w, sub_face.getlength(tr(sub)))) + 6 if sub else 0)
                face = fit_font(size, True, item["label"], label_w, 10)
            d.text((label_x, mid), clip(face, item["label"], label_w),
                   font=face, fill=color, anchor="lm")
            if sub:
                d.text((W - 9, mid), clip(sub_face, sub, sub_w),
                       font=sub_face, fill=sub_color, anchor="rm")

        shown = len(layout)
        if len(self.items) > shown:
            first = layout[0][0]
            track_top, track_bot = top + 2, top + rows * row_h - 5
            d.rectangle((W - 3, track_top, W - 1, track_bot), fill="#1a2530")
            span = track_bot - track_top
            bar = max(6, int(span * shown / len(self.items)))
            offset = int((span - bar) * first / max(1, len(self.items) - shown))
            d.rectangle((W - 3, track_top + offset, W - 1, track_top + offset + bar),
                        fill=ACCENT)

        # 提示行与 toast 条同在 y≈127-135，toast 出现时让位，避免两层文字叠在一起
        if not self._toast_active():
            d.text((8, 130), self._list_hint(), font=font(9), fill=DIM, anchor="lm")
        self._footer(d, self._footer_labels())
        self._toast_bar(d)

    def _footer_labels(self):
        """列表屏底栏：品牌页第 5 格给搜索/清空，我的遥控器/自学方案给删除。"""
        labels = list(FOOTER_LIST)
        if self.screen == "brands":
            labels[4] = "清空" if self.query else ""
        elif self.screen == "types":
            labels[4] = "清空" if getattr(self, "type_query", "") else ""
        elif self.screen == "mylearned":
            cur = self.items[self.sel] if self.items and self.sel < len(self.items) else None
            labels[2] = "发射" if (cur and cur.get("kind") == "single") else "打开"
            labels[3] = "改名"
            labels[4] = "删除"
        elif self.screen == "learntypes":
            labels[4] = "导入"
        elif self.screen == "import":
            cur = self.items[self.sel] if self.items and self.sel < len(self.items) else None
            labels[2] = "导入" if (cur and cur.get("kind") == "import_file") else "打开"
        elif self.screen == "groups":
            # 从自学遥控器退回方案页后，8 的删除动作一直存在，底栏也必须同步。
            cur = self.items[self.sel] if self.items and self.sel < len(self.items) else None
            if cur and cur.get("kind") == "learned":
                labels[4] = "删除"
        return labels

    def _list_hint(self):
        if self.screen == "groups":
            # 按光标所在那条方案判定：同一品牌下可能 state / pulse 混排
            cur = self.items[self.sel] if self.items and self.sel < len(self.items) else None
            g = cur["data"] if cur else None
            if cur and cur.get("kind") == "learned":
                return "Enter 直接用 · 8 删除（只删自学）"
            if cur and cur.get("kind") == "auto":
                return "Enter 进入手动配对 · 5 发射 · 6 有响应 · 7 无响应"
            if g and g.get("kind") == "state":
                return "Enter 载入空调状态遥控 · ESC 返回"
            if g and not g.get("power"):
                return "Enter 载入码表 · ESC 返回"
            return "Enter 试发电源码并载入码表"
        if self.screen == "types":
            if getattr(self, "type_query", ""):
                return "Enter 进入 · 退格删字 · 8 清空恢复全部类目"
            return "4/5 选类目 · 直接打字搜品牌/类目（如 tcl）"
        if self.screen == "brands":
            if self.query:
                return tr("命中 %d 条 · 退格删字 · 8 清空") % len(self.items)
            return "直接按首字母筛选(如 hx/t) · 4/5 上下"
        if self.screen == "mylearned":
            if self._cur_learned():
                return "R 续录 · TAB 切分类 · 7 改名 · 8 删除 · ESC 返回"
            if len(getattr(self, "my_tabs", [])) > 1:
                return "TAB/ZC 切分类 · 7 改名 · 8 删除 · ESC 返回"
            return "Enter 打开/发射 · 7 改名 · 8 删除 · ESC 返回"
        if self.screen == "learntypes":
            return "Enter 进入 · 8 导入 Flipper Zero .ir 文件"
        if self.screen == "import":
            if not self._import_count:
                return "此目录没有 .ir 文件 · Enter 打开目录 · ESC 返回"
            return "Z/C 翻页 · Enter 打开/导入 · ESC 返回"
        return "F/X 上下 · Enter 进入 · ESC 返回"

    def _remote_hint(self, pages, page):
        """右上只说明光标路径；直接红外键标注在各自格子里。"""
        hint = tr("FXZC 移动 · Enter 选定")
        if pages > 1:
            hint = tr("%d/%d 页 · %s") % (page + 1, pages, hint)
        if (self.group and self.group.get("kind") != "learned"
                and len(self.group["keysetids"]) > 1):
            hint += tr(" · TAB 换码")
        return hint

    def _remote_cell_label(self, name, slot=None):
        if self.ac:
            label = AC_LABELS.get(name, name)
            if slot is not None and 0 <= slot < len(GRID_SLOT_KEYS):
                return "%s · %s" % (label, GRID_SLOT_KEYS[slot])
            return label
        label = ir_label(name)
        if self._layout_mode() == "panel":
            if slot is not None and 0 <= slot < len(GRID_SLOT_KEYS):
                return "%s · %s" % (label, GRID_SLOT_KEYS[slot])
            return label
        for slot, (_pos, key, aliases) in REMOTE_LAYOUT.items():
            # 只标在该快捷键真正发送的那个键上（例如同时有 Exit 和 Back 时只标 Back）；
            # 没有这个键时标在网格的占位格上，与 arrange_remote_keys 一致
            target = _find_key(self.remote_keys_all, aliases)
            if target is None:
                target = aliases[0] if slot.startswith("custom") else "返回" if slot == "back" else None
            if name == target:
                return "%s · %s" % (label, key)
        return label

    def _remote_cell_available(self, name):
        if self.ac:
            return True
        if self.group and self.group.get("kind") == "learned":
            return bool((self.group.get("labels") or {}).get(name))
        return name in self.remote_keys_all

    # 遥控器屏 ---------------------------------------------------

    def _draw_remote(self, d):
        if getattr(self, "learned_remote", None):
            title = self.learned_remote
            if getattr(self, "_learned_imported", False):
                title = title.replace("自学·", "", 1)
        elif self.model:
            title = self.model["name"]
        elif self.brand:
            title = self.brand["name"]
        else:
            title = "遥控器"
        self._header(d, title, "%dkHz" % (self.freq // 1000))

        if self.job.running:
            self._center_text(d, tr(self.job.label) + "…")
            self._footer(d, ["", "", "", "返回", ""])
            self._toast_bar(d)
            return

        total = len(self.ir_keys)
        if total == 0:
            self._center_text(d, "该方案没有可用按键")
            self._footer(d, ["", "", "", "返回", ""])
            self._toast_bar(d)
            return

        page = self.grid_sel // GRID_PER_PAGE
        pages = (total + GRID_PER_PAGE - 1) // GRID_PER_PAGE
        if self.ac:
            info = "%s %s" % (getattr(self, "_ac_status", "目标"), self.ac.summary(self.ac_state))
        else:
            info = tr("%d 键") % len(self.remote_keys_all)
            info += tr(" · R 续录") if self.learned_remote else tr(" · R 补录")
        if (self.group and self.group.get("kind") != "learned"
                and len(self.group["keysetids"]) > 1):
            info += tr(" · 码表 %d/%d") % (self.keyset_pos + 1, len(self.group["keysetids"]))
        d.text((8, 25), info, font=font(9), fill=DIM, anchor="lm")
        if self.sending:
            d.text((W - 8, 25), "发送中…", font=font(9), fill=ACCENT, anchor="rm")
        else:
            right_hint = self._remote_hint(pages, page)
            room = 150
            if i18n.is_english():
                room = W - 16 - 8 - int(font(9).getlength(tr(info)))
            face = fit_font(9, False, right_hint, room)
            d.text((W - 8, 25), clip(face, right_hint, room), font=face,
                   fill=DIM, anchor="rm")

        # 三列九宫格整体居中；每格与实体键盘 YUI/HJK/VBN 一一对应。
        cw, ch, gap = 88, 28, 4
        x0 = (W - (GRID_COLS * cw + (GRID_COLS - 1) * gap)) // 2
        y0 = 34
        for slot in range(GRID_PER_PAGE):
            idx = page * GRID_PER_PAGE + slot
            if idx >= total:
                break
            col, row = slot % GRID_COLS, slot // GRID_COLS
            x = x0 + col * (cw + gap)
            y = y0 + row * (ch + gap)
            name = self.ir_keys[idx]
            selected = idx == self.grid_sel
            if name is None:
                d.rounded_rectangle((x, y, x + cw, y + ch), radius=5,
                                    fill="#101920", outline="#1b2933")
                continue
            available = self._remote_cell_available(name)
            d.rounded_rectangle((x, y, x + cw, y + ch), radius=5,
                                fill=ACCENT if selected else "#16222c",
                                outline=ACCENT if selected else "#243543")
            label = self._remote_cell_label(name, slot)
            color = SEL_TXT if selected else (FG if available else DIM)
            face = fit_font(11, selected, label, cw - 6)
            d.text((x + cw / 2, y + ch / 2), clip(face, label, cw - 6),
                   font=face, fill=color, anchor="mm")

        footer_labels = AC_FOOTER if self.ac else [lbl for lbl, _k in self._remote_footer()]
        self._footer(d, footer_labels)
        self._toast_bar(d)

    # ---------------------------------------------------------- 主循环

    def run(self):
        while self.running:
            for code, value in self.kb.poll(0.05):
                self.on_key(code, value)
            if self.job.done:
                self.poll_job()
            self._autotest_tick()
            self._learn_tick()
            if self.toast and self.toast[0] and time.time() > self.toast[1]:
                self.toast = ("", 0.0, FG)
                self.dirty = True
            if self.dirty:
                self.draw()
                self.dirty = False

    def close(self):
        self.job.cancel()
        if hasattr(self, "_ac_worker"):
            self._ac_worker.shutdown(wait=False, cancel_futures=True)
        if self.kb is not None:
            self.kb.close()


# ---------------------------------------------------------------- 自检

def shot_mode(outdir):
    """用真实码库数据渲染每一屏成 PNG，用于无摄像头时校验排版。"""
    os.makedirs(outdir, exist_ok=True)
    app = App(fb=None, kb=None)
    _, _, error = app.job.wait(40)
    if error:
        print("devices error:", error)
        return 1
    app.poll_job()
    app.draw()
    app.last_frame.save(os.path.join(outdir, "01-types.png"))

    dev = next((x for x in app.devices if "电视" in x["name"]), app.devices[0])
    app.open_brands(dev)
    _, _, error = app.job.wait(45)
    if error:
        print("brands error:", error)
        return 1
    app.poll_job()
    app.draw()
    app.last_frame.save(os.path.join(outdir, "02-brands.png"))

    brand = next((b for b in app.brands if b["name"] in ("创维", "海信", "TCL")), app.brands[0])
    app.sel = next((i for i, it in enumerate(app.items) if it["data"] is brand), 0)
    app._clamp_view()
    app.draw()
    app.last_frame.save(os.path.join(outdir, "03-brands-sel.png"))

    app._search_start()
    for ch in "XM":
        app._key_search(ch, 1)
    app.draw()
    app.last_frame.save(os.path.join(outdir, "03b-brands-search.png"))
    app.searching, app.query = False, ""

    app.open_groups(brand)
    _, _, error = app.job.wait(45)
    if error:
        print("tree error:", error)
        return 1
    app.poll_job()
    app.draw()
    app.last_frame.save(os.path.join(outdir, "04-groups.png"))

    if not app.groups:
        print(tr("该品牌无方案"))
        return 1
    app.sel = 0
    app.draw()
    app.last_frame.save(os.path.join(outdir, "05-groups-sel.png"))

    app.open_pair(app.groups[0], test=False)
    _, _, error = app.job.wait(60)
    if error:
        print("pair error:", error)
        return 1
    app.poll_job()
    app.draw()
    app.last_frame.save(os.path.join(outdir, "06-remote.png"))
    app.grid_sel = min(4, len(app.ir_keys) - 1)
    app.toast = (tr("已发送 %s · %d 段") % ("音量+", 168), time.time() + 90, ACCENT)
    app.draw()
    app.last_frame.save(os.path.join(outdir, "07-remote-toast.png"))
    if len(app.ir_keys) > GRID_PER_PAGE:
        app.grid_sel = GRID_PER_PAGE
        app.draw()
        app.last_frame.save(os.path.join(outdir, "08-remote-page2.png"))

    # 空调状态页：品牌/方案组都挑第一个（有缓存码表时基本就是小米），任何一步
    # 失败就跳过，不让截图流程整体失败。
    ac = next((x for x in app.devices if "空调" in x["name"]), None)
    if ac:
        app.toast = None          # 别把上一屏的「已发送…」带到空调页
        app.open_brands(ac)
        if not app.job.wait(45)[2]:
            app.poll_job()
            acb = next((x for x in app.brands if x["name"] == "小米"),
                       app.brands[0] if app.brands else None)
            if acb is not None:
                app.open_groups(acb)
                if not app.job.wait(60)[2]:
                    app.poll_job()
                    if app.groups:
                        app.open_pair(app.groups[0], test=False)
                        if not app.job.wait(60)[2]:
                            app.poll_job()
                            app.draw()
                            app.last_frame.save(os.path.join(outdir, "09-ac.png"))
    print(tr("remote: %d 键 %dHz %s 前12=%s") % (
        len(app.ir_keys), app.freq, app.model, app.ir_keys[:12]))
    print("saved:", outdir)
    return 0


def fbtest():
    """写测试图案 → 读回逐行比对 → 还原原内容，验证 fb 路径而不留痕迹。"""
    fb = Framebuffer()
    n = fb.bpp // 8
    print("fb %dx%d %dbpp stride=%d" % (fb.width, fb.height, fb.bpp, fb.stride))
    backup = fb.snapshot()
    try:
        image = Image.new("RGB", (W, H), "#102030")
        d = ImageDraw.Draw(image)
        d.rectangle((0, 0, 159, H), fill="#ff0000")
        d.rectangle((160, 0, W - 1, H), fill="#00ff00")
        fb.show(image)
        raw, _ = fb._pack(image)
        bad = []
        for y in range(H):
            start = (y + fb.yoff) * fb.stride + fb.xoff * n
            if bytes(fb.mem[start:start + W * n]) != raw[y * W * n:(y + 1) * W * n]:
                bad.append(y)
        print(tr("逐行比对 %d 行:") % H, "PASS" if not bad else "FAIL %s" % bad[:6])
        return 0 if not bad else 1
    finally:
        fb.restore(backup)
        fb.close()


def main(argv):
    if "--shot" in argv:
        idx = argv.index("--shot")
        return shot_mode(argv[idx + 1] if len(argv) > idx + 1 else "/tmp/irremote-shots")
    if "--fbtest" in argv:
        return fbtest()

    fb = kb = app = None
    try:
        fb = Framebuffer()
        kb = Keyboard()
        app = App(fb=fb, kb=kb)
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(tr("启动失败: %s\n") % exc)
        if kb:
            kb.close()
        if fb:
            fb.close()
        return 1

    def stop(_signum, _frame):
        if app:
            app.running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        app.run()
    finally:
        app.close()
        fb.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
