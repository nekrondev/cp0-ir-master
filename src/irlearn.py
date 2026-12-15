# -*- coding: utf-8 -*-
# Copyright 2026 wl4s5n. Licensed under Apache-2.0.
"""红外学习：用原机 IR Remote 相同的 LIRC 协议录制并忠实回放。

接收：/dev/lirc1，LIRC_MODE2；高 8 位是事件类型，低 24 位是微秒时长。
发送：/dev/lirc0，LIRC_MODE_PULSE；直接写入小端 uint32 时长相邻数组。
存储：~/.local/share/cp0-ir-master/learned.json

存储的 timings 从 pulse 开始，pulse / space 交替，单位微秒。协议识别只用于
界面展示，不再把学习到的原始波形擅自重编码成 NEC。
"""
import fcntl
import json
import os
import select
import shutil
import struct
import tempfile
import time

from i18n import tr

DEV_RX = "/dev/lirc1"
DEV_TX = "/dev/lirc0"


def _default_data_dir():
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "share"
    )
    return os.path.join(base, "cp0-ir-master")


DATA_DIR = _default_data_dir()
DB_PATH = os.path.join(DATA_DIR, "learned.json")
LOG_PATH = os.path.join(DATA_DIR, "learn.log")
LOG_MAX_BYTES = 128 * 1024

REMOTE_NAME = "我的遥控器"
KEY_NAMES = ["电源", "上", "下", "左", "右", "音量+", "音量-", "菜单", "返回",
             "静音", "信号源"]

MIN_FRAME = 8
MAX_EVENTS = 4096
FRAME_GAP = 12000
SPACE_END_US = 100000       # 超长空闲意味着本次按键结束；保留常见的帧间重复间隔
RX_TIMEOUT_US = 130000
RX_SILENCE_SEC = 0.18       # 驱动不报 timeout 时的用户态断帧兜底
LIRC_MAX_DURATION = 0x00FFFFFF

# Linux UAPI lirc.h：_MODE2 接收，_PULSE 发送。
LIRC_MODE_PULSE = 2
LIRC_MODE2 = 4
_IOC_WRITE = 1
_IOC_READ = 2


def _ioc(direction, typ, nr, size=4):
    return (direction << 30) | (size << 16) | (ord(typ) << 8) | nr


LIRC_SET_SEND_MODE = _ioc(_IOC_WRITE, "i", 17)
LIRC_SET_REC_MODE = _ioc(_IOC_WRITE, "i", 18)
LIRC_SET_SEND_CARRIER = _ioc(_IOC_WRITE, "i", 19)
LIRC_SET_SEND_DUTY_CYCLE = _ioc(_IOC_WRITE, "i", 21)
LIRC_SET_REC_TIMEOUT = _ioc(_IOC_WRITE, "i", 24)
LIRC_SET_REC_TIMEOUT_REPORTS = _ioc(_IOC_WRITE, "i", 25)
LIRC_GET_FEATURES = _ioc(_IOC_READ, "i", 0)

LIRC_PULSE = 0x01000000
LIRC_SPACE = 0x02000000
LIRC_FREQUENCY = 0x03000000
LIRC_TIMEOUT = 0x04000000
LIRC_OVERRUN = 0x05000000
LIRC_VALUE_MASK = 0x00FFFFFF
LIRC_MODE2_MASK = 0xFF000000


# ---------------------------------------------------------------- 存储
def _ensure_dir(path=None):
    target = os.path.dirname(path) if path else DATA_DIR
    if target:
        os.makedirs(target, exist_ok=True)


def write_log(msg):
    """记录采集与发送结果；超限时自动截断保留尾部，日志失败不能影响红外业务。"""
    try:
        _ensure_dir(LOG_PATH)
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > LOG_MAX_BYTES:
            try:
                with open(LOG_PATH, "rb") as fh:
                    fh.seek(-LOG_MAX_BYTES // 2, os.SEEK_END)
                    tail = fh.read()
                nl = tail.find(b"\n")
                if nl >= 0:
                    tail = tail[nl + 1:]
                with open(LOG_PATH, "wb") as fh:
                    fh.write(tail)
            except OSError:
                pass
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except OSError:
        pass


def _read_json_dict(path):
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("JSON root must be dict")
    return data


def load_db():
    bak = DB_PATH + ".bak"
    try:
        data = _read_json_dict(DB_PATH)
        data.setdefault("remotes", {})
        return data
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        # 保留损坏文件以便排查，避免掉电损坏后静默丢数据
        try:
            if os.path.exists(DB_PATH):
                os.replace(DB_PATH, DB_PATH + ".corrupt")
        except OSError:
            pass
    try:
        data = _read_json_dict(bak)
        data.setdefault("remotes", {})
        return data
    except (OSError, ValueError):
        return {"remotes": {}}


def save_db(db):
    _ensure_dir(DB_PATH)
    folder = os.path.dirname(DB_PATH) or "."
    fd, tmp = tempfile.mkstemp(prefix=".learned-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(db, f, ensure_ascii=False, indent=1)
        if os.path.exists(DB_PATH) and os.path.getsize(DB_PATH) > 0:
            try:
                shutil.copy2(DB_PATH, DB_PATH + ".bak")
            except OSError:
                pass
        os.replace(tmp, DB_PATH)
        tmp = None
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def remote_keys(name=REMOTE_NAME):
    remote = load_db()["remotes"].get(name) or {}
    keys = remote.get("keys") or {}
    return [(k, v) for k, v in keys.items() if isinstance(v, list) and v]


def remote_freq(name=REMOTE_NAME):
    return (load_db()["remotes"].get(name) or {}).get("frequency", 38000)


def next_key_name(name=REMOTE_NAME):
    used = {k for k, _ in remote_keys(name)}
    for cand in KEY_NAMES:
        if cand not in used:
            return cand
    index = len(used) + 1
    while ("键%d" % index) in used:
        index += 1
    return "键%d" % index


def _forget_signal(remote, key_name):
    """Imported keys carry their own carrier and toggle variant; a new recording replaces both."""
    for field in ("freqs", "alt"):
        (remote.get(field) or {}).pop(key_name, None)


def store_key(key_name, timings, frequency=38000, name=REMOTE_NAME):
    clean = _clean_timings(timings)
    if len(clean) < MIN_FRAME:
        raise ValueError(tr("红外波形太短，拒绝保存"))
    db = load_db()
    remote = db["remotes"].setdefault(name, {"frequency": frequency, "keys": {}})
    remote["frequency"] = int(frequency or 38000)
    remote.setdefault("keys", {})[key_name] = clean
    _forget_signal(remote, key_name)
    save_db(db)
    return key_name


def drop_key(key_name, name=REMOTE_NAME):
    db = load_db()
    remote = db["remotes"].get(name) or {}
    keys = remote.get("keys") or {}
    keys.pop(key_name, None)
    remote["keys"] = keys
    _forget_signal(remote, key_name)
    db["remotes"][name] = remote
    save_db(db)


# ---------------------------------------------------------------- 波形格式
def parse_event(line):
    """兼容 ir-ctl 文本：pulse 和 space 都必须保留，timeout 只表示帧尾。"""
    parts = line.split()
    if len(parts) != 2 or not parts[1].isdigit():
        return None
    kind, value = parts[0].lower(), int(parts[1])
    if kind == "timeout":
        kind = "space"
    if kind not in ("pulse", "space"):
        return None
    return kind, value


def mode2_event(word):
    """解析原机相同的 32 位 MODE2 字：高 8 位类型，低 24 位时长。"""
    word = int(word) & 0xFFFFFFFF
    flag = word & LIRC_MODE2_MASK
    duration = word & LIRC_VALUE_MASK
    if flag == LIRC_PULSE:
        return ("pulse", duration) if duration else None
    if flag in (0, LIRC_SPACE):
        return ("space", duration) if duration else None
    if flag == LIRC_TIMEOUT:
        return ("timeout", duration)
    if flag == LIRC_OVERRUN:
        return ("overrun", duration)
    # 频率等其他报告不属于波形，明确忽略。
    return None


def _events_to_timings(events):
    """去掉帧前空闲，合并同类型相邻段，返回从 pulse 开始的交替时长。"""
    out = []
    last_kind = None
    for kind, duration in events or []:
        if kind not in ("pulse", "space"):
            continue
        duration = abs(int(duration))
        if duration <= 0:
            continue
        if not out and kind != "pulse":
            continue
        if kind == last_kind:
            out[-1] += duration
        else:
            out.append(duration)
            last_kind = kind
    if out and len(out) % 2 == 0:
        out.pop()                       # 帧尾 space 不影响发射
    return out


def _timings_to_events(timings):
    return [("pulse" if i % 2 == 0 else "space", int(us))
            for i, us in enumerate(timings)]


def _clean_timings(timings):
    try:
        out = [int(us) for us in timings]
    except (TypeError, ValueError) as exc:
        raise ValueError(tr("红外波形不是有效时长数组")) from exc
    if any(us <= 0 for us in out):
        raise ValueError(tr("红外波形包含非正数时长"))
    if len(out) % 2 == 0:
        out.pop()                       # 去掉末尾 space，不能改变前面的交替关系
    return out


def to_timings(frame):
    return _events_to_timings(frame)


def guess_frequency(_timings):
    """解调后的 gpio_ir_recv 波形不含载波周期，无法可靠反推；使用通用默认值。"""
    return 38000


def parse_recording_text(text):
    """读取原机 .ir 文件，返回 (carrier_hz, timings)，用作黄金样本与迁移。"""
    carrier = 38000
    raw = None
    for line in text.splitlines():
        if line.startswith("carrier_hz="):
            carrier = int(line.split("=", 1)[1])
        elif line.startswith("raw_us="):
            raw = [int(v) for v in line.split("=", 1)[1].split(",") if v.strip()]
    if raw is None:
        raise ValueError(tr("原机录音缺少 raw_us"))
    events = [("pulse" if value > 0 else "space", abs(value)) for value in raw]
    timings = _events_to_timings(events)
    if len(timings) < MIN_FRAME:
        raise ValueError(tr("原机录音没有完整红外波形"))
    return carrier, timings


# ---------------------------------------------------------------- 接收
def _set_u32(fd, request, value):
    fcntl.ioctl(fd, request, struct.pack("<I", int(value)))


def features(device=DEV_RX):
    try:
        fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        buf = bytearray(4)
        fcntl.ioctl(fd, LIRC_GET_FEATURES, buf, True)
        return {"ok": True, "features": struct.unpack("<I", bytes(buf))[0]}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        os.close(fd)


def _capture_events(seconds=20.0, on_tick=None, device=DEV_RX, stop_event=None):
    if stop_event is not None and stop_event.is_set():
        return []
    if not os.path.exists(device):
        raise FileNotFoundError(tr("%s 不存在：gpio_ir_recv overlay 未启用？") % device)
    try:
        fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        raise RuntimeError(tr("红外接收器打不开：%s") % exc) from exc

    events = []
    pending = b""
    start = time.monotonic()
    deadline = start + float(seconds)
    last_data = start
    try:
        # 不在打开前切 RAW，也不 pkill 其他进程；占用和驱动错误如实上报。
        _set_u32(fd, LIRC_SET_REC_MODE, LIRC_MODE2)
        try:
            _set_u32(fd, LIRC_SET_REC_TIMEOUT_REPORTS, 1)
            _set_u32(fd, LIRC_SET_REC_TIMEOUT, RX_TIMEOUT_US)
        except OSError as exc:
            write_log("rx timeout reports unavailable: %s" % exc)

        while True:
            if stop_event is not None and stop_event.is_set():
                return []
            now = time.monotonic()
            remain = deadline - now
            if remain <= 0:
                break
            if on_tick is not None:
                on_tick(max(0.0, remain))
            ready = select.select([fd], [], [], min(0.05, remain))[0]
            if stop_event is not None and stop_event.is_set():
                return []
            if not ready:
                if events and now - last_data >= RX_SILENCE_SEC:
                    break
                continue
            try:
                chunk = os.read(fd, 512)
            except BlockingIOError:
                continue
            except OSError as exc:
                raise RuntimeError(tr("读取红外失败：%s") % exc) from exc
            if not chunk:
                break
            last_data = time.monotonic()
            pending += chunk
            complete = len(pending) - (len(pending) % 4)
            for offset in range(0, complete, 4):
                word = struct.unpack_from("<I", pending, offset)[0]
                event = mode2_event(word)
                if event is None:
                    continue
                kind, duration = event
                if kind == "overrun":
                    raise RuntimeError(tr("红外接收溢出，请重新学习这个键"))
                if kind == "timeout":
                    if len(_events_to_timings(events)) >= MIN_FRAME:
                        return events
                    events = []
                    continue
                if not events and kind != "pulse":
                    continue            # 丢弃开始录制前的长空闲
                if kind == "space" and duration >= SPACE_END_US:
                    if len(_events_to_timings(events)) >= MIN_FRAME:
                        return events
                    events = []
                    continue
                events.append(event)
                if len(events) > MAX_EVENTS:
                    raise RuntimeError(tr("红外波形异常过长，请短按遥控器按键"))
            pending = pending[complete:]
    finally:
        os.close(fd)
    return events


def _strip_nec_repeats(timings):
    """裁掉尾部因手指按稍久而录进来的 NEC 重复帧（gap + 9ms/2.25ms/0.56ms）。"""
    out = list(timings)
    while len(out) >= 71:
        gap, p1, s1, p2 = out[-4], out[-3], out[-2], out[-1]
        if (gap >= 15000 and 7000 <= p1 <= 10500
                and 1800 <= s1 <= 2800 and 300 <= p2 <= 950):
            out = out[:-4]
        else:
            break
    return out


def capture(seconds=20.0, device=DEV_RX, stop_event=None, on_tick=None):
    """录一次按键，返回规范化的 [(pulse/space, us), ...]；支持 stop_event 立即释放设备。"""
    events = _capture_events(seconds, on_tick=on_tick, device=device,
                             stop_event=stop_event)
    if stop_event is not None and stop_event.is_set():
        return []
    timings = _strip_nec_repeats(_events_to_timings(events))
    if len(timings) < MIN_FRAME:
        write_log("rx empty events=%d" % len(events))
        return []
    write_log("rx ok n=%d head=%s" % (len(timings), timings[:10]))
    return _timings_to_events(timings)


def capture_auto(seconds=20.0, on_tick=None, device=DEV_RX, stop_event=None):
    """界面入口：只走已经与原机对齐的 MODE2 路径，不再静默切换实现。"""
    frame = capture(seconds, on_tick=on_tick, device=device,
                    stop_event=stop_event)
    if not frame:
        return {}
    return {"src": "lirc-mode2", "scancode": 0, "timings": to_timings(frame)}


# ---------------------------------------------------------------- 发送
def send_pulses(timings, carrier=38000, device=DEV_TX, duty_cycle=50):
    """按原机方式直写 uint32 时长；原机 .ir 默认占空比为 50%。"""
    values = _clean_timings(timings)
    if len(values) < MIN_FRAME:
        raise ValueError(tr("红外波形太短，拒绝发送"))
    if any(us > LIRC_MAX_DURATION for us in values):
        raise ValueError(tr("红外脉冲时长超过 LIRC 上限"))
    carrier = int(carrier or 38000)
    payload = struct.pack("<%dI" % len(values), *values)

    try:
        fd = os.open(device, os.O_WRONLY)
    except OSError as exc:
        raise RuntimeError(tr("红外发射器打不开：%s") % exc) from exc
    try:
        _set_u32(fd, LIRC_SET_SEND_MODE, LIRC_MODE_PULSE)
        _set_u32(fd, LIRC_SET_SEND_CARRIER, carrier)
        try:
            _set_u32(fd, LIRC_SET_SEND_DUTY_CYCLE, int(duty_cycle))
        except OSError:
            pass                    # 不支持设置占空比时使用驱动当前值
        view = memoryview(payload)
        written = 0
        while written < len(payload):
            count = os.write(fd, view[written:])
            if count <= 0:
                raise OSError(tr("LIRC 短写"))
            written += count
    except OSError as exc:
        write_log("tx error %s" % exc)
        raise RuntimeError(tr("红外发射失败：%s") % exc) from exc
    finally:
        os.close(fd)
    write_log("tx ok n=%d carrier=%d" % (len(values), carrier))
    return True


def play(freq, timings):
    """忠实回放学习到的波形；NEC 等协议识别不参与重编码。"""
    return send_pulses(timings, freq or 38000)


# ---------------------------------------------------------------- 匹配与展示
def _flat(timings):
    out = []
    for item in timings or []:
        value = item[1] if isinstance(item, (tuple, list)) and len(item) >= 2 else item
        try:
            out.append(abs(int(value)))
        except (TypeError, ValueError):
            continue
    while len(out) > 1 and out[-1] >= FRAME_GAP:
        out.pop()
    return out


def frame_score(a, b, tol=0.30):
    """两段时序的相似度 0.0~1.0；输入必须先经过正确采集。"""
    fa, fb = _flat(a), _flat(b)
    if len(fa) < 6 or len(fb) < 6:
        return 0.0
    la, lb = len(fa), len(fb)
    len_pen = min(la, lb) / float(max(la, lb))
    good = 0.0
    for x, y in zip(fa, fb):
        maximum = max(x, y, 1)
        err = abs(x - y) / float(maximum)
        if err <= tol:
            good += 1.0 - err
        elif err <= tol * 1.6:
            good += 0.5 * (1.0 - err)
    return max(0.0, min(1.0, good / float(max(la, lb)) * (0.5 + 0.5 * len_pen)))


def same_code(a, b, tol=0.30):
    return frame_score(a, b, tol) >= 0.70


def nec_decode(timings):
    """仅用于展示 NEC/NECext 摘要（按标准 NEC LSB-first 解码并校验 cmd 反码）；播放始终使用原始波形。"""
    values = _flat(timings)
    if len(values) < 66:
        return None
    start = -1
    for i in range(0, min(len(values) - 2, 6)):
        if 7000 <= values[i] <= 10000 and 3500 <= values[i + 1] <= 5000:
            start = i
            break
    if start < 0:
        return None
    pairs = list(zip(values[start + 2::2], values[start + 3::2]))
    if len(pairs) < 32:
        return None
    bits = [1 if space > 1000 else 0 for _pulse, space in pairs[:32]]

    def _lsb_byte(chunk):
        val = 0
        for idx, bit in enumerate(chunk):
            val |= (bit << idx)
        return val

    addr = _lsb_byte(bits[0:8])
    inv_addr = _lsb_byte(bits[8:16])
    cmd = _lsb_byte(bits[16:24])
    inv_cmd = _lsb_byte(bits[24:32])
    if (cmd ^ inv_cmd) != 0xFF:
        return None
    extended = (addr ^ inv_addr) != 0xFF
    return addr, cmd, extended


def code_text(timings):
    try:
        code = nec_decode(timings)
    except Exception:
        code = None
    if code is None:
        return ""
    addr, cmd, extended = code
    return "NEC%s 0x%02X%02X" % ("ext" if extended else "", addr, cmd)


def describe(timings):
    base = tr("%d 段 · %.1f ms") % (len(timings), sum(timings) / 1000.0)
    code = code_text(timings)
    return (base + "  " + code) if code else base


# ---------------------------------------------------------------- 学习键位
COMMON_KEYS = ["电源", "上", "下", "左", "右", "音量+", "音量-", "菜单", "返回"]

TYPE_KEYS = {
    "电视": ["电源", "上", "下", "左", "右", "确定", "音量+", "音量-", "静音", "菜单", "返回"],
    "电视机顶盒": ["电源", "确定", "上", "下", "左", "右", "音量+", "音量-", "静音", "菜单", "返回"],
    "空调": ["电源", "温度+", "温度-", "模式", "风速", "上下扫风", "左右扫风", "定时"],
    "风扇": ["电源", "风速+", "风速-", "风速", "摇头", "风类", "定时"],
    "盒子": ["电源", "确定", "上", "下", "左", "右", "主页", "音量+", "音量-", "菜单", "返回"],
    "功放": ["电源", "音量+", "音量-", "静音", "播放/暂停", "信号源", "上", "下", "左", "右", "确定"],
    "DVD": ["电源", "播放", "暂停", "停止", "出仓", "快进", "快退", "上", "下", "左", "右", "确定", "菜单", "返回"],
    "投影仪": ["电源", "信号源", "菜单", "返回", "上", "下", "左", "右", "确定", "音量+", "音量-", "冻结"],
    "卫星电视": ["电源", "确定", "上", "下", "左", "右", "音量+", "音量-", "静音", "菜单", "返回"],
    "单反": ["快门", "延时", "回放", "菜单", "显示"],
    "灯泡": ["电源", "亮度+", "亮度-", "色温+", "色温-", "夜灯", "定时"],
    "空气净化器": ["电源", "风速+", "风速-", "自动", "睡眠", "定时", "灯光"],
    "热水器": ["电源", "温度+", "温度-", "模式", "预约", "定时"],
    "电饭煲": ["电源", "开始", "保温", "预约", "模式", "取消"],
}

CUSTOM_LEARN_KEYS = ["自定义1", "自定义2", "自定义3"]


def keys_for(type_name):
    # 频道加减不再进入学习引导；其他扩展功能统一放到三个自定义键。
    base = [k for k in TYPE_KEYS.get(type_name or "", COMMON_KEYS)
            if k not in ("频道+", "频道-")]
    return base + list(CUSTOM_LEARN_KEYS)


def new_remote(type_name="自定义"):
    db = load_db()
    remotes = db.setdefault("remotes", {})
    n = 1
    while ("自学·%s #%d" % (type_name, n)) in remotes:
        n += 1
    name = "自学·%s #%d" % (type_name, n)
    remotes[name] = {"frequency": 38000, "keys": {}, "type": type_name, "seq": n}
    save_db(db)
    return name


def import_remote(title, type_name, keys):
    """Store a complete remote in one write. keys: [(name, carrier, timings, alternate or None)].

    "freqs" holds the carrier per key, "alt" the second waveform of protocols with a toggle bit.
    """
    db = load_db()
    remotes = db.setdefault("remotes", {})
    name, n = "自学·" + title, 2
    while name in remotes:
        name, n = "自学·%s #%d" % (title, n), n + 1
    remotes[name] = {
        "frequency": int(keys[0][1]), "type": type_name, "imported": True,
        "seq": max([int(r.get("seq") or 0) for r in remotes.values()] or [0]) + 1,
        "keys": {k: _clean_timings(wave) for k, _f, wave, _a in keys},
        "freqs": {k: int(freq) for k, freq, _w, _a in keys},
        "alt": {k: _clean_timings(alt) for k, _f, _w, alt in keys if alt},
    }
    save_db(db)
    return name


def remote_meta(name):
    return (load_db().get("remotes") or {}).get(name) or {}


def list_learned():
    db = load_db()
    out = []
    for name, remote in (db.get("remotes") or {}).items():
        out.append((name, remote.get("type") or "自定义", len(remote.get("keys") or {})))
    out.sort(key=lambda item: ((db.get("remotes") or {})[item[0]].get("seq") or 0, item[0]))
    return out


def delete_remote(name):
    db = load_db()
    remotes = db.get("remotes") or {}
    if name not in remotes:
        return False
    remotes.pop(name, None)
    save_db(db)
    return True


def rename_remote(old_name, new_name):
    new_name = (new_name or "").strip()
    if not new_name or old_name == new_name:
        return False
    db = load_db()
    remotes = db.get("remotes") or {}
    if old_name not in remotes or new_name in remotes:
        return False
    remotes[new_name] = remotes.pop(old_name)
    save_db(db)
    return True


# ---------------------------------------------------------------------- 快捷单键 & 补录覆盖

def store_single(label, timings, frequency=38000, category="单键"):
    """存一条独立红外波形为快捷单键（类似官方固件，一键直发）。"""
    clean = _clean_timings(timings)
    if len(clean) < MIN_FRAME:
        raise ValueError(tr("红外波形太短，拒绝保存"))
    base = (label or "单键").strip() or "单键"
    db = load_db()
    singles = db.setdefault("singles", {})
    name = base
    n = 2
    while name in singles:
        name = "%s #%d" % (base, n)
        n += 1
    singles[name] = {
        "frequency": int(frequency or 38000),
        "timings": clean,
        "category": category or "单键",
        "seq": len(singles) + 1,
    }
    save_db(db)
    return name


def list_singles():
    db = load_db()
    return _extract_singles(db)


def _extract_learned(db):
    remotes = db.get("remotes") or {}
    out = []
    for name, remote in remotes.items():
        out.append((name, remote.get("type") or "自定义", len(remote.get("keys") or {})))
    out.sort(key=lambda item: (remotes[item[0]].get("seq") or 0, item[0]))
    return out


def _extract_singles(db):
    singles = db.get("singles") or {}
    out = []
    for name, info in singles.items():
        if isinstance(info, dict) and info.get("timings"):
            out.append((name, info.get("category") or "单键",
                        int(info.get("frequency") or 38000), len(info["timings"])))
    out.sort(key=lambda item: ((singles.get(item[0]) or {}).get("seq") or 0, item[0]))
    return out


def list_all_local():
    """单次读取 learned.json，同时返回 (自学整机列表, 快捷单键列表)，减少 TF 卡重复 I/O。"""
    db = load_db()
    return _extract_learned(db), _extract_singles(db)


def get_single(name):
    info = (load_db().get("singles") or {}).get(name) or {}
    timings = info.get("timings")
    if isinstance(timings, list) and timings:
        return int(info.get("frequency") or 38000), list(timings)
    return None, None


def delete_single(name):
    db = load_db()
    singles = db.get("singles") or {}
    if name not in singles:
        return False
    singles.pop(name, None)
    save_db(db)
    return True


def rename_single(old_name, new_name):
    new_name = (new_name or "").strip()
    if not new_name or old_name == new_name:
        return False
    db = load_db()
    singles = db.get("singles") or {}
    if old_name not in singles or new_name in singles:
        return False
    singles[new_name] = singles.pop(old_name)
    save_db(db)
    return True


# 1.0.0 补录页只有固定英文预设。仅映射意义一致的旧键，避免把「电源」
# 错派给「关机」，或把「菜单」错派给「主页」。
_LEGACY_NAMES = {
    "vol+": ("volume_up", "volume+", "volup", "音量+"),
    "vol-": ("volume_down", "volume-", "voldown", "音量-"),
    "source": ("input", "tv_av", "video", "信号源"),
    "mute": ("muting", "静音"), "back": ("return", "返回"),
    "power": ("电源",), "ok": ("确定",), "menu": ("菜单",), "home": ("主页",),
    "up": ("上",), "down": ("下",), "left": ("左",), "right": ("右",),
}


def override_name(by_mid, key_name, names=None):
    """返回命中的存储键。旧版别名只在当前整张码表中有唯一目标时生效。"""
    key = str(key_name)
    if key in by_mid:
        return key
    if not by_mid:
        return None
    norm = key.strip().lower()
    available = [str(k).strip().lower() for k in names or ()]
    hits = [k for k in by_mid if k.strip().lower() == norm]
    if hits:
        return hits[0] if len(hits) == 1 and available.count(norm) <= 1 else None
    if norm not in available:
        return None
    for old, aliases in _LEGACY_NAMES.items():
        if norm in aliases and sum(k == old or k in aliases for k in available) == 1:
            legacy = [k for k, v in by_mid.items() if k.strip().lower() == old
                      and isinstance(v, dict) and not v.get("actual")]
            return legacy[0] if len(legacy) == 1 else None
    return None


def store_override(mid, key_name, timings, frequency=38000, names=None):
    """给在线遥控器（mid）的单个键补录/覆盖原始波形。"""
    clean = _clean_timings(timings)
    if len(clean) < MIN_FRAME:
        raise ValueError(tr("红外波形太短，拒绝保存"))
    db = load_db()
    overrides = db.setdefault("overrides", {})
    by_mid = overrides.setdefault(str(mid), {})
    previous = override_name(by_mid, key_name, names)
    if previous is not None and previous != str(key_name):
        del by_mid[previous]
    by_mid[str(key_name)] = {
        "frequency": int(frequency or 38000),
        "timings": clean,
        "actual": bool(names),
    }
    save_db(db)
    return str(key_name)


def get_override(mid, key_name, names=None):
    by_mid = list_overrides(mid)
    info = by_mid.get(override_name(by_mid, key_name, names))
    if isinstance(info, dict) and info.get("timings"):
        return int(info.get("frequency") or 38000), list(info["timings"])
    return None, None


def list_overrides(mid):
    return dict((load_db().get("overrides") or {}).get(str(mid)) or {})


def restore_override(mid, key_name, names):
    db = load_db()
    by_mid = (db.get("overrides") or {}).get(str(mid)) or {}
    stored = override_name(by_mid, key_name, names)
    if stored is None:
        return False
    del by_mid[stored]
    save_db(db)
    return True
