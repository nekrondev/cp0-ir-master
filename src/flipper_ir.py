#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read Flipper Zero infrared files (.ir) into raw LIRC waveforms.

Supports "IR signals file" and "IR library file", both `raw` signals and every
`parsed` protocol of the Flipper firmware. The protocol encoders are written
from the public protocol descriptions.

A waveform is a list of microseconds: mark, space, mark ... mark.
"""

import math
import os
import re

from i18n import tr

MAX_BYTES = 1024 * 1024
MAX_KEYS = 120
# Limits of the kernel LIRC transmitter: odd count below 1024, 500 ms in total
MAX_PULSES = 1023
MAX_TOTAL_US = 500000
MIN_PULSES = 8
FRAME_GAP_US = 8000


# ---------------------------------------------------------------- encoders

def _bits(value, count):
    """Least significant bit first."""
    return [(value >> i) & 1 for i in range(count)]


def _msb(value, count):
    return [(value >> i) & 1 for i in range(count - 1, -1, -1)]


def _distance(header, mark, zero, one, bits):
    """Pulse distance coding plus stop mark."""
    out = list(header)
    for bit in bits:
        out += [mark, one if bit else zero]
    return out + [mark]


def _repeat(frame, count, gap):
    out = list(frame)
    for _ in range(count - 1):
        out += [gap] + list(frame)
    return out


def _levels(items):
    """(level, us) half bits -> alternating waveform starting and ending on a mark."""
    out, last = [], 0
    for level, us in items:
        if not out and not level:
            continue
        if out and level == last:
            out[-1] += us
        else:
            out.append(us)
            last = level
    if len(out) % 2 == 0:
        out.pop()
    return out


def _nec(bits):
    return _distance((9000, 4500), 560, 560, 1690, bits)


def _enc_nec(a, c, _t):
    a, c = a & 0xFF, c & 0xFF
    return _nec(_bits(a, 8) + _bits(a ^ 0xFF, 8) + _bits(c, 8) + _bits(c ^ 0xFF, 8))


def _enc_necext(a, c, _t):
    return _nec(_bits(a, 16) + _bits(c, 16))


def _enc_nec42(a, c, _t):
    return _nec(_bits(a, 13) + _bits(~a, 13) + _bits(c, 8) + _bits(~c, 8))


def _enc_nec42ext(a, c, _t):
    return _nec(_bits(a, 26) + _bits(c, 16))


def _enc_samsung(a, c, _t):
    return _distance((4500, 4500), 550, 550, 1650,
                     _bits(a, 8) + _bits(a, 8) + _bits(c, 8) + _bits(~c, 8))


def _enc_rca(a, c, _t):
    return _distance((4000, 4000), 500, 1000, 2000,
                     _bits(a, 4) + _bits(c, 8) + _bits(~a, 4) + _bits(~c, 8))


def _enc_pioneer(a, c, _t):
    frame = _distance((8500, 4225), 500, 500, 1500,
                      _bits(a, 8) + _bits(~a, 8) + _bits(c, 8) + _bits(~c, 8))
    return _repeat(frame, 2, 26500)


def _enc_kaseikyo(a, c, _t):
    vendor = (a >> 8) & 0xFFFF
    parity = vendor ^ (vendor >> 8)
    parity = (parity ^ (parity >> 4)) & 0xF
    data = [vendor & 0xFF, vendor >> 8,
            parity | ((a >> 4) & 0xF) << 4,
            (a & 0xF) | (c & 0xF) << 4,
            ((a >> 24) & 3) << 6 | (c >> 4) & 0x3F]
    data.append(data[2] ^ data[3] ^ data[4])
    return _distance((3456, 1728), 432, 432, 1296,
                     [bit for byte in data for bit in _bits(byte, 8)])


def _sirc(address_bits):
    def encode(a, c, _t):
        frame = [2400]
        for bit in _bits(c, 7) + _bits(a, address_bits):
            frame += [600, 1200 if bit else 600]
        # Sony remotes always send the frame at least three times, every 45 ms
        return _repeat(frame, 3, 45000 - sum(frame))
    return encode


def _rc5(field_bit):
    def encode(a, c, toggle):
        half = []
        for bit in [1, field_bit, toggle] + _msb(a, 5) + _msb(c, 6):
            half += [(1 - bit, 888), (bit, 888)]        # 1 = space then mark
        return _levels(half)
    return encode


def _enc_rc6(a, c, toggle):
    half = [(1, 2666), (0, 889)]
    for pos, bit in enumerate([1, 0, 0, 0, toggle] + _msb(a, 8) + _msb(c, 8)):
        us = 888 if pos == 4 else 444                   # toggle bit is twice as long
        half += [(bit, us), (1 - bit, us)]              # 1 = mark then space
    return _levels(half)


# name -> (carrier, encoder, has toggle bit)
PROTOCOLS = {
    "nec": (38000, _enc_nec, False), "necext": (38000, _enc_necext, False),
    "nec42": (38000, _enc_nec42, False), "nec42ext": (38000, _enc_nec42ext, False),
    "samsung32": (38000, _enc_samsung, False), "rca": (38000, _enc_rca, False),
    "pioneer": (40000, _enc_pioneer, False), "kaseikyo": (38000, _enc_kaseikyo, False),
    "sirc": (40000, _sirc(5), False), "sirc15": (40000, _sirc(8), False),
    "sirc20": (40000, _sirc(13), False),
    "rc5": (36000, _rc5(1), True), "rc5x": (36000, _rc5(0), True),
    "rc6": (36000, _enc_rc6, True),
}


def encode(protocol, address, command, toggle=0):
    """(carrier, waveform) of one key press; KeyError for an unknown protocol."""
    carrier, encoder, _has_toggle = PROTOCOLS[protocol.strip().lower()]
    return carrier, encoder(address, command, toggle)


# ---------------------------------------------------------------- file format

def _le_bytes(text):
    """'EE 87 00 00' -> 0x87EE"""
    return int.from_bytes(bytes(int(part, 16) for part in text.split()), "little")


def _records(text):
    """Yield one {field: value} per signal."""
    current = None
    for line in text.lstrip("﻿").splitlines():
        key, sep, value = line.partition(":")
        if not sep or line.startswith("#"):
            continue
        key, value = key.strip().lower(), value.strip()
        if key == "name":
            if current:
                yield current
            current = {"name": value}
        elif current is not None:
            current.setdefault(key, value)
    if current:
        yield current


def _fit(wave):
    """Cut a long recording (usually held-key repeats) at a frame gap the driver accepts."""
    if len(wave) <= MAX_PULSES and sum(wave) <= MAX_TOTAL_US:
        return wave
    total, best = 0, 0
    for i, us in enumerate(wave[:MAX_PULSES + 1]):
        if i % 2 and us >= FRAME_GAP_US and i >= MIN_PULSES:
            best = i
        total += us
        if total > MAX_TOTAL_US:
            break
    return wave[:best]


def signal(record):
    """(carrier, waveform, alternate waveform or None); ValueError/KeyError if unusable."""
    kind = record.get("type", "").lower()
    if kind == "parsed":
        address, command = _le_bytes(record["address"]), _le_bytes(record["command"])
        protocol = record["protocol"]
        carrier, wave = encode(protocol, address, command, 0)
        alternate = None
        if PROTOCOLS[protocol.strip().lower()][2]:
            alternate = encode(protocol, address, command, 1)[1]
        return carrier, wave, alternate
    if kind == "raw":
        wave = [int(v) for v in record["data"].split()]
        if len(wave) % 2 == 0:
            wave = wave[:-1]
        if any(us <= 0 for us in wave):
            raise ValueError("non-positive duration")
        wave = _fit(wave)
        if len(wave) < MIN_PULSES:
            raise ValueError("too short")
        carrier = float(record.get("frequency") or 38000)
        if not (math.isfinite(carrier) and 10000 <= carrier <= 500000):   # also 1e400, nan
            raise ValueError("carrier")
        carrier = int(carrier)
        return carrier, wave, None
    raise ValueError("type")


# ---------------------------------------------------------------- key names

# Flipper files use free-form names. Common spellings are mapped to the names
# of the code library, so that they get their place on the remote.
_ALIASES = {
    "power": "power pwr on_off onoff power_toggle power_on_off power_on/off on/off standby",
    "poweron": "power_on pwr_on", "power_off": "pwr_off",
    "vol+": "vol_up volume_up volume+ volup vol_+ volume_+ v+ vol_plus",
    "vol-": "vol_dn vol_down volume_down volume_dn volume- voldown voldn vol_- volume_- v- vol_minus",
    "ch+": "ch_next ch_up channel_up channel_next channel+ chup ch_+ channel_+ program_up prog+ p+",
    "ch-": "ch_prev ch_down ch_dn channel_down channel_prev channel_dn channel- chdown chdn ch_- channel_- "
           "program_down prog- p-",
    "mute": "muting vol_mute", "ok": "enter select center centre",
    "up": "up_arrow arrow_up cursor_up nav_up", "down": "dn down_arrow arrow_down cursor_down nav_down",
    "left": "left_arrow arrow_left cursor_left nav_left",
    "right": "right_arrow arrow_right cursor_right nav_right",
    "back": "return", "input": "inputs input_source", "home": "home_menu",
    "previous": "prev skip_back skip_prev track_prev", "next": "skip_next skip_forward track_next",
    "ff": "fast_forward fast_fwd ffwd fwd fastforward", "rew": "rewind rw fast_back fast_rewind rwd",
    "播放/暂停": "play_pause play/pause pause_play playpause play_pa",
    "info": "information", "settings": "setting", "subtitle": "subtitles cc",
    "brightness+": "bright_up brightness_up bright+ brighter", "brightness-": "bright_down brightness_down "
                   "bright_dn bright- dimmer",
    "temp+": "temp_up", "temp-": "temp_down temp_dn",
    "fanspeed+": "speed_up fan_up speed+ fan_speed_up", "fanspeed-": "speed_down speed_dn fan_down "
                 "speed- fan_speed_down",
    "wind_speed": "speed fan_speed", "shake_wind": "oscillate oscillation osc rotate",
}
_CANONICAL = {alias: name for name, aliases in _ALIASES.items() for alias in aliases.split()}
for _digit in "0123456789":
    for _form in ("num_%s", "num%s", "digit_%s", "key_%s", "button_%s", "number_%s"):
        _CANONICAL[_form % _digit] = _digit


def key_name(name):
    norm = re.sub(r"\s+", "_", name.strip().lower())
    if norm in _ALIASES:
        return norm
    return _CANONICAL.get(norm) or " ".join(name.replace("_", " ").split())[:24] or "?"


def _unique(name, used):
    candidate, n = name, 2
    while candidate.lower() in used:
        candidate, n = "%s %d" % (name, n), n + 1
    used.add(candidate.lower())
    return candidate


# Folder and file words as used by the common Flipper code collections
_CATEGORIES = (
    ("电视机顶盒", "cable settop stb dvb"), ("盒子", "streaming roku firestick firetv appletv chromecast"),
    ("投影仪", "projector projectors beamer"),
    ("空调", "ac acs aircon airconditioner conditioner conditioners hvac"),
    ("空气净化器", "purifier purifiers"),
    ("风扇", "fan fans"), ("DVD", "dvd bluray blu vcr"),
    ("功放", "audio soundbar soundbars receiver receivers amplifier amp speaker speakers stereo"),
    ("灯泡", "led leds light lights lighting bulb lamp"), ("单反", "camera cameras"),
    ("电视", "tv tvs television televisions"),
)


def guess_category(path, names):
    """Category from the file name, then its folders (nearest first), then the keys."""
    stem = os.path.splitext(path)[0]
    for part in reversed(stem.replace("\\", "/").split("/")[-4:]):
        words = set(re.findall(r"[a-z]+", part.lower()))
        for category, hints in _CATEGORIES:
            if words & set(hints.split()):
                return category
    names = set(names)
    if "ch+" in names or ("vol+" in names and names & {"input", "source"}):
        return "电视"
    return "自定义"


def load(path):
    """Read a file, see parse()."""
    if os.path.getsize(path) > MAX_BYTES:
        raise ValueError(tr("文件太大"))
    with open(path, encoding="utf-8", errors="replace") as fh:
        return parse(fh.read(), path)


_FILETYPE = re.compile(r"^\s*filetype\s*:(.*)$", re.I | re.M)


def is_ir_file(text):
    """Flipper "IR signals file" / "IR library file" and compatible ones such as "Bruce IR File"."""
    head = _FILETYPE.search(text.lstrip("\ufeff")[:300])
    return bool(head) and re.search(r"\bir\b", head.group(1), re.I) is not None


def usable_signals(text, cache=None):
    """(record, carrier, wave, alternate) of every signal that can be sent.

    cache: optional dict reused across files for parsed signals.
    """
    for record in _records(text):
        key = None
        if cache is not None and record.get("type", "").lower() == "parsed":
            key = (record.get("protocol"), record.get("address"), record.get("command"))
        if key is not None and key in cache:
            result = cache[key]
        else:
            try:
                result = signal(record)
            except (KeyError, ValueError, ArithmeticError):
                result = None
            if key is not None:
                cache[key] = result
        if result is not None:
            yield (record,) + tuple(result)


def parse(text, path, keep=None):
    """File content -> {"title", "type", "keys": [(name, carrier, wave, alternate)], "skipped"}.

    Over MAX_KEYS signals, those for which keep(wave) is true are kept first;
    the rest are filled up in file order.
    """
    if not is_ir_file(text):
        raise ValueError(tr("不是 Flipper Zero 红外文件"))
    total = sum(1 for _record in _records(text))
    signals = list(usable_signals(text))
    if len(signals) > MAX_KEYS:
        wanted = [i for i, sig in enumerate(signals) if keep and keep(sig[2])][:MAX_KEYS]
        chosen = set(wanted)
        for i in range(len(signals)):
            if len(chosen) >= MAX_KEYS:
                break
            chosen.add(i)
        signals = [sig for i, sig in enumerate(signals) if i in chosen]
    used = set()
    keys = [(_unique(key_name(record["name"]), used), carrier, wave, alternate)
            for record, carrier, wave, alternate in signals]
    skipped = total - len(keys)
    if not keys:
        raise ValueError(tr("文件里没有可用的信号"))
    title = " ".join(os.path.splitext(os.path.basename(path))[0].replace("_", " ").split())
    return {"title": title[:32] or "Flipper", "keys": keys, "skipped": skipped,
            "type": guess_category(path, [k[0] for k in keys])}


# ---------------------------------------------------------------- file browser

def _size(path):
    try:
        size = os.path.getsize(path)
    except OSError:
        return ""
    return "%d B" % size if size < 1024 else "%d kB" % ((size + 512) // 1024)


def volumes():
    """Mounted removable media."""
    out = []
    for base in ("/media", "/run/media", "/mnt"):
        level = [base]
        for _depth in range(3):
            nxt = []
            for folder in level:
                try:
                    if os.path.ismount(folder):
                        out.append(folder)
                    else:
                        nxt += [e.path for e in os.scandir(folder) if e.is_dir()]
                except OSError:
                    continue
            level = nxt
    return sorted(out)


def list_folder(path):
    """(sub folders, [(.ir file, size text)]), hidden entries left out. OSError if unreadable."""
    folders, files = [], []
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_dir():
                    folders.append(entry.name)
                elif entry.name.lower().endswith(".ir") and entry.is_file():
                    files.append((entry.name, _size(entry.path)))
            except OSError:
                continue
    return sorted(folders, key=str.casefold), sorted(files, key=lambda f: f[0].casefold())
