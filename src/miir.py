#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright 2026 RealOuO; modified 2026 wl4s5n (Apache-2.0).
# Modified: direct LIRC PULSE transmit, timing cache, STB spid, hex key fix, cached brand trees.
"""miir.py — 小米万能遥控码库内核（CardputerZero 红外收发）

码库来源：ysard/mi_remote_database 逆向的小米 IRDB（米家万能遥控同源）
解密链  ：Base64 -> AES-ECB(32 字符 ASCII 作 key) -> rstrip -> GZIP -> JSON(微秒时长)
发射    ：/dev/lirc0  (gpio-ir-tx,  GPIO12)
接收    ：/dev/lirc1  (gpio_ir_recv, GPIO13)

用法：
  ./miir.py devices
  ./miir.py brands 1 小米
  ./miir.py models 1 153
  ./miir.py keys   153_5122
  ./miir.py code   153_5122 power
  ./miir.py send   153_5122 power
  ./miir.py raw    /tmp/x.ir 38000
  ./miir.py listen 5
"""
import base64
import functools
import gzip
import hashlib
import hmac
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

import i18n
from i18n import tr

# ---------------------------------------------------------------- 常量
SERVER = "https://sg-urc.io.mi.com"
URL_TOKEN = "0f9dfa001cba164d7bda671649c50abf"
URL_SKEY = "581582928c881b42eedce96331bff5d3"
PATTERN_KEY = "fd7e915003168929c1a9b0ec32a60788"  # 32 字符 => AES-256
UA = "okhttp/3.8.0"
DEV_TX = "/dev/lirc0"
DEV_RX = "/dev/lirc1"


def _cache_dir():
    """缓存目录：遵循 XDG，不写死任何用户名/绝对路径。"""
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(
        os.path.expanduser("~"), ".cache"
    )
    return os.path.join(base, "cp0-ir-master")


CACHE_DIR = _cache_dir()
CACHE_TTL = 30 * 86400

VENDOR_BY_PREFIX = {"xm_": "mi", "kk_": "kk", "mx_": "mx", "yk_": "yk"}


class OfflineError(RuntimeError):
    """码库请求失败（没网 / DNS 挂了 / 服务器不可达）。

    单独一个类型，是为了让界面能把「离线」和「码库里没有这个品牌」区分开——
    以前统一抛 URLError，界面只能显示一句「读取失败」。
    """


def net_ok(timeout=1.5):
    """极轻量的联网探测：优先探测目标码库域名，再回退通用 DNS，避免海外/限 53 端口环境误判。"""
    import socket

    for host, port in (("sg-urc.io.mi.com", 443), ("223.5.5.5", 53), ("1.1.1.1", 53)):
        try:
            socket.create_connection((host, port), timeout=timeout).close()
            return True
        except OSError:
            continue
    return False


# ---------------------------------------------------------------- HTTP
def _build_url(prefix, params, country="CN"):
    """按小米 App 的 anti-replay 方式拼 url：固定参数 + 业务参数 + opaque 签名"""
    fixed = [
        ("country", country),
        ("version", 6034),
        ("ts", int(time.time() * 1000)),
        ("nonce", random.randint(-500000000, 500000000)),
    ]
    query = urllib.parse.urlencode(fixed + list(params))
    path_url = prefix + "?" + query
    sig = hmac.new(
        URL_SKEY.encode(), (path_url + "&token=" + URL_TOKEN).encode(), hashlib.sha1
    ).hexdigest()
    return SERVER + path_url + "&opaque=" + sig


def _cache_path(key):
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in key)
    return os.path.join(CACHE_DIR, safe + ".json")


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def _http_json(url, cache_key=None, ttl=CACHE_TTL, validate=None):
    """带磁盘缓存的 GET；缓存能显著减少重复请求

    网络失败的降级顺序（离线也能用）：
      1. 缓存未过期      -> 直接用
      2. 缓存已过期      -> 先记下，联网失败时拿它兜底
      3. 联网失败且无缓存 -> 抛 OfflineError（界面据此显示「没网」而不是「读取失败」）
    """
    stale = None
    if cache_key:
        path = _cache_path(cache_key)
        cached = _read_json(path)
        if cached is not None and (validate is None or validate(cached)):
            try:
                if time.time() - os.path.getmtime(path) < ttl:
                    return cached
            except OSError:
                pass
            stale = cached

    try:
        req = urllib.request.Request(
            url, headers={"accept-encoding": "gzip", "user-agent": UA}
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            body = resp.read()
            if "gzip" in resp.headers.get("content-encoding", ""):
                try:
                    body = gzip.decompress(body)
                except Exception:
                    pass
        data = json.loads(body)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        if stale is not None:
            # 离线兜底：旧缓存总比「读取失败」强
            return stale
        if net_ok():
            raise OfflineError(tr("码库服务器没响应（网络通但连不上）")) from exc
        raise OfflineError(tr("设备没联网，码库读不到")) from exc

    if validate is not None and not validate(data):
        # HTTP 200 也可能是空数据或不可解码的码表，不能覆盖任何旧副本。
        return stale if stale is not None else {}
    if cache_key and _cacheable_response(data):
        try:
            _write_json(path, data)
        except OSError:
            pass  # 缓存仅用于提速，写入失败不影响本次读取。
    elif stale is not None:
        return stale
    return data


def _cacheable_response(data):
    """仅缓存有效响应，防止服务端临时错误/空数据/空树被长期缓存。"""
    if not isinstance(data, dict):
        return False
    code = data.get("code")
    if code not in (None, 0, "0"):
        return False
    status = data.get("status")
    if status not in (None, 0, "0"):
        return False
    payload = data.get("data")
    if payload is None:
        return False
    if isinstance(payload, (list, dict)) and not payload:
        return False
    if (isinstance(payload, dict) and "tree" in payload and "others" in payload
            and not payload.get("tree") and not payload.get("others")):
        return False
    return True


# ---------------------------------------------------------------- 解密
def _aes_ecb_decrypt(raw, key):
    """AES-ECB 解密。用 openssl 子进程，避免依赖 pycryptodome"""
    key_bytes = key if isinstance(key, (bytes, bytearray)) else str(key).encode("utf-8")
    n = len(key_bytes)
    if n not in (16, 24, 32):
        raise ValueError(tr("AES key 长度必须是 16/24/32 字节，当前 %d") % n)
    algo = {16: "aes-128-ecb", 24: "aes-192-ecb", 32: "aes-256-ecb"}[n]
    openssl = shutil.which("openssl")
    if not openssl:
        raise RuntimeError(tr("找不到 openssl，无法解密码库"))
    proc = subprocess.run(
        [openssl, "enc", "-d", "-" + algo, "-K", bytes(key_bytes).hex(), "-nopad"],
        input=raw,
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(tr("AES 解密失败: %s") % proc.stderr.decode("utf-8", "replace")[:200])
    return proc.stdout


def decrypt_pattern(encoded, secret_key=None):
    """Base64 -> AES -> 去尾部空白 -> GZIP -> 微秒时长数组

    :param encoded: 型号 JSON 里 key 字段的 Base64 密文
    :param secret_key: 型号自带 seceret_key（可选，覆盖全局 key）
    :return: list[int] 交替的 mark/space 微秒时长，首项是 pulse
    """
    if not encoded or not isinstance(encoded, str):
        raise ValueError(tr("空密文"))
    raw = base64.b64decode(encoded)
    key = secret_key or PATTERN_KEY
    plain = b""
    try:
        plain = _aes_ecb_decrypt(raw, key).rstrip()
    except ValueError:
        if not secret_key:
            raise
    if plain[:2] != b"\x1f\x8b":
        # 型号自带 key 可能是 hex 形式，直接转 bytes 传入，避免经 latin-1 再 UTF-8 编码损坏高字节
        if secret_key:
            try:
                plain = _aes_ecb_decrypt(raw, bytes.fromhex(secret_key)).rstrip()
            except Exception:
                pass
    if plain[:2] != b"\x1f\x8b":
        raise ValueError(tr("解密结果不是 GZIP（key 不匹配？头部 %s）") % plain[:2].hex())
    return json.loads(gzip.decompress(plain).decode("utf-8"))


# ---------------------------------------------------------------- 查询
def devices():
    """返回 [{deviceid, name}]"""
    j = _http_json(_build_url("/controller/device/1", []), "devices")
    out = []
    for d in _as_list(j.get("data")):
        lang = d.get("language") or []
        name = ""
        for item in lang:
            if isinstance(item, dict) and item.get("lang") in ("zh", "cn", "zh_CN"):
                name = item.get("name") or ""
                break
        if not name and lang and isinstance(lang[0], dict):
            name = lang[0].get("name") or ""
        out.append({"deviceid": d.get("deviceid"), "name": name or ("设备%s" % d.get("deviceid"))})
    return out


def brands(deviceid):
    """返回 [{brandid, name}]，按 brandid 去重保留首次出现"""
    j = _http_json(
        _build_url("/controller/brand/list/1", [("devid", deviceid)]),
        "brands_%s" % deviceid,
    )
    seen, out = set(), []
    for b in _as_list(j.get("data")):
        bid = b.get("brandid")
        if bid in seen:
            continue
        seen.add(bid)
        for info in b.get("info") or []:
            if isinstance(info, dict) and info.get("country") == "EN":
                i18n.add_brand(b.get("name"), info.get("name"))
        out.append({"brandid": bid, "name": b.get("name") or str(bid)})
    return out


def _fetch_match_tree(deviceid, brandid):
    """拉取品牌/运营商匹配树。

    电视机顶盒（devid=2）的 brands 接口返回的是广电/IPTV 运营商 ID，
    匹配树接口要求传 spid 而不是 brandid（传 brandid 会固定返回空树）。
    """
    is_stb = str(deviceid) == "2"
    primary_key = "spid" if is_stb else "brandid"
    cache_name = "tree_stb_%s_%s" % (deviceid, brandid) if is_stb else "tree_%s_%s" % (deviceid, brandid)
    j = _http_json(
        _build_url(
            "/controller/match/tree/1",
            [("devid", deviceid), ("miyk", 1), (primary_key, brandid), ("power", 1)],
        ),
        cache_name,
    )
    data = j.get("data") or {}
    if is_stb and not (data.get("tree") or {}).get("nodes") and not data.get("others"):
        # 少数普通品牌机顶盒仍走 brandid，兜底再查一次
        j2 = _http_json(
            _build_url(
                "/controller/match/tree/1",
                [("devid", deviceid), ("miyk", 1), ("brandid", brandid), ("power", 1)],
            ),
            "tree_%s_%s" % (deviceid, brandid),
        )
        data2 = j2.get("data") or {}
        if (data2.get("tree") or {}).get("nodes") or data2.get("others"):
            return data2
    return data


def models(deviceid, brandid):
    """返回该品牌的型号列表 [{id, name, vendor}]"""
    data = _fetch_match_tree(deviceid, brandid)
    out = []

    for node in (data.get("tree") or {}).get("nodes") or []:
        for mid in node.get("keysetids") or []:
            out.append({"id": mid, "name": node.get("name") or "", "vendor": _guess_vendor(mid)})

    for other in data.get("others") or []:
        mid = other.get("_id")
        if not mid:
            continue
        src = other.get("source")
        out.append({
            "id": mid,
            "name": other.get("name") or "",
            "vendor": src if src in ("mi", "kk", "mx", "yk") else _guess_vendor(mid),
        })
    return out


def brand_tree(deviceid, brandid):
    """品牌匹配树：按「试发电源码」分组的方案列表

    小米码库里没有型号名称：品牌下只有一组组候选码表（keysetids），
    每组共用一条电源码（ir_zip_key），靠试发确认哪组可用，
    这与米家 App 的配遥控器流程一致。
    """
    data = _fetch_match_tree(deviceid, brandid)
    tree = data.get("tree") or {}
    groups = []
    for node in tree.get("nodes") or []:
        if node.get("level") != 1:
            continue
        groups.append({
            "index": node.get("index"),
            "frequency": node.get("frequency") or 38000,
            "power": node.get("ir_zip_key"),
            "keysetids": node.get("keysetids") or [],
            "children": node.get("children_index") or [],
            "kind": "pulse",           # 普通脉冲码表，可直接解密发射
        })

    if not groups:
        # API 不返回分组树时，码表直接列在 data.others。
        # ⚠️ others 只是「响应形态」，不代表码表类型：
        #   type=2 是空调状态帧（1002 模板 + Lua 校验 + 位时序，需拼帧）；
        #   type=1 / 无 type 是普通脉冲码表（每键一段 AES 密文，解密后直接发）。
        # 风扇/盒子/功放/投影仪/单反/灯泡/热水器等都属于后者；
        # 同一个空调品牌里也会混着 type=1 的普通码表（格力、海尔等），
        # 所以必须逐条读 others[].type，不能按设备或品牌一刀切。
        others = [o for o in (data.get("others") or []) if o.get("_id")]

        def order_of(o):
            try:
                return int(o.get("order") or 0)
            except (TypeError, ValueError):
                return 0

        for i, o in enumerate(sorted(others, key=order_of)):
            mid = o["_id"]
            try:
                freq = int(o.get("frequency") or 38000)
            except (TypeError, ValueError):
                freq = 38000
            groups.append({
                "index": i,
                "frequency": freq,
                "power": None,        # 没有现成的电源码密文，不能试发
                "keysetids": [mid],
                "children": [],
                "vendor": o.get("source") or _guess_vendor(mid),
                "kind": "state" if str(o.get("type") or "") == "2" else "pulse",
            })
    return {"frequency": tree.get("frequency") or 38000, "groups": groups}


def cached_brand_trees(deviceid):
    """扫描本地磁盘缓存中该设备类目下已下载过的全部品牌方案树（纯本地、不联网）。

    返回 [(brandid_str, groups_list), ...]；用于「听码匹配」优先秒扫本地缓存。
    """
    if not os.path.isdir(CACHE_DIR):
        return []
    prefixes = ("tree_%s_" % deviceid, "tree_stb_%s_" % deviceid)
    out = []
    seen = set()
    try:
        entries = sorted(os.listdir(CACHE_DIR))
    except OSError:
        return []
    for fname in entries:
        if not fname.endswith(".json"):
            continue
        stem = fname[:-5]
        bid = None
        for pfx in prefixes:
            if stem.startswith(pfx):
                bid = stem[len(pfx):]
                break
        if not bid or bid in seen:
            continue
        path = os.path.join(CACHE_DIR, fname)
        try:
            with open(path, encoding="utf-8") as fh:
                j = json.load(fh)
        except Exception:
            continue
        data = (j.get("data") or {}) if isinstance(j, dict) else {}
        tree = data.get("tree") or {}
        groups = []
        for node in tree.get("nodes") or []:
            if node.get("level") != 1:
                continue
            groups.append({
                "index": node.get("index"),
                "frequency": node.get("frequency") or 38000,
                "power": node.get("ir_zip_key"),
                "keysetids": node.get("keysetids") or [],
                "children": node.get("children_index") or [],
                "kind": "pulse",
            })
        if groups:
            seen.add(bid)
            out.append((bid, groups))
    return out


def _vendor_candidates(matchid):
    """型号 ID 前缀不一定可靠（如 153_5122 其实属于 kk 库），按优先级逐个试"""
    first = _guess_vendor(matchid)
    return [first] + [v for v in ("mi", "kk", "mx", "yk") if v != first]


def _remote_record(response, matchid, vendor):
    """把 API 返回的列表或字典统一为 remote() 的结构。"""
    if not _cacheable_response(response):
        return None
    data = response["data"]
    if isinstance(data, list):
        data = data[0]
    if not isinstance(data, dict):
        return None
    return {
        "id": data.get("_id") or matchid, "vendor": vendor,
        "frequency": data.get("frequency") or 38000,
        "type": data.get("type"), "secret_key": data.get("seceret_key"),
        "keys": data.get("key"),
    }


def _usable_remote(data):
    """普通表抽验电源或一个实际按键。状态表只检查模板与波形，不执行 Lua。"""
    if not isinstance(data, dict):
        return False
    keys = data.get("keys")
    if not isinstance(keys, dict) or not keys:
        return False
    try:
        if int(data.get("frequency") or 38000) <= 0:
            return False
        if str(data.get("type")) == "2" or (keys.get("1002") and (keys.get("1522") or keys.get("1518"))):
            import kkac
            fields = kkac.AcConfig(keys).fields_for(1)
            if not bytes.fromhex(fields.get(1002, "")):
                return False
            if fields.get(309):
                return any(kkac._ints(row) for row in fields[309].split("|"))
            return bool(kkac._ints(fields.get(301)) and kkac._ints(fields.get(302)))
        # 与 timing() 一样传入码表自己的密钥。少数码表先存内部字段，跳过无效项。
        for name in sorted(keys, key=lambda k: k.strip().lower() != "power"):
            if name.strip().lower() == "repeat_code":
                continue
            try:
                timings = decrypt_pattern(keys[name], data.get("secret_key"))
                if isinstance(timings, list) and timings and all(int(t) > 0 for t in timings):
                    return True
            except Exception:
                continue
        return False
    except Exception:
        return False


def _pin_path(matchid, vendor):
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    token = hashlib.sha256(json.dumps([matchid, vendor]).encode()).hexdigest()
    return os.path.join(base, "cp0-ir-master", "codebooks", token + ".json")


def _pinned_remote(matchid, vendor):
    for v in [vendor] if vendor else _vendor_candidates(matchid):
        data = _read_json(_pin_path(matchid, v))
        if _usable_remote(data) and data.get("vendor") == v:
            return data
    return None


def cached_remote(matchid, vendor=None):
    """只读离线副本及磁盘缓存，不受 30 天 TTL 限制，绝不发起请求。"""
    pinned = _pinned_remote(matchid, vendor)
    if pinned:
        return pinned
    for v in [vendor] if vendor else _vendor_candidates(matchid):
        payload = _read_json(_cache_path("code_%s_%s" % (matchid, v)))
        data = _remote_record(payload, matchid, v)
        if _usable_remote(data):
            return data
    return None


def pin_remote(matchid, vendor=None, data=None):
    """留存收藏的独立码表。只在新建时返回来源，以便收藏写入失败时撤回。"""
    if data is None:
        data = cached_remote(matchid, vendor)
        if data is None:
            return None
    vendor = vendor or data.get("vendor")
    if _pinned_remote(matchid, vendor):
        return None
    if not vendor or not _usable_remote(data):
        raise ValueError(tr("码表无法验证"))
    _write_json(_pin_path(matchid, vendor), dict(data, vendor=vendor))
    remote.cache_clear()
    timing.cache_clear()
    return vendor


def unpin_remote(matchid, vendor=None):
    """仅在删除或覆盖收藏提交后清理独立副本，普通缓存不动。"""
    for v in [vendor] if vendor else _vendor_candidates(matchid):
        try:
            os.remove(_pin_path(matchid, v))
        except OSError:
            continue
        remote.cache_clear()
        timing.cache_clear()


@functools.lru_cache(maxsize=32)
def remote(matchid, vendor=None):
    """优先读取已收藏的本地码表，其他型号按 vendor 顺序尝试码库。"""
    pinned = _pinned_remote(matchid, vendor)
    if pinned:
        return pinned
    candidates = [vendor] if vendor else _vendor_candidates(matchid)
    for v in candidates:
        response = _http_json(
            _build_url("/controller/code/1", [("matchid", matchid), ("vendor", v)]),
            "code_%s_%s" % (matchid, v),
            validate=lambda j: _usable_remote(_remote_record(j, matchid, v)),
        )
        data = _remote_record(response, matchid, v)
        if data:
            return data
    raise LookupError(tr("型号 %s 在 vendor=%s 下都没有按键") % (matchid, ",".join(candidates)))


def key_names(matchid, vendor=None):
    return list(remote(matchid, vendor)["keys"].keys())


@functools.lru_cache(maxsize=512)
def timing(matchid, key, vendor=None):
    """返回 (frequency, [微秒...])；解码结果驻留内存，连按不重复读盘/解密。"""
    r = remote(matchid, vendor)
    cipher = r["keys"].get(key)
    if cipher is None:
        raise KeyError(tr("该型号没有按键 %r，可选：%s") % (key, ", ".join(r["keys"]) or "(空)"))
    return r["frequency"], decrypt_pattern(cipher, r.get("secret_key"))


def _as_list(data):
    if isinstance(data, dict):
        return data.get("data") or []
    return data or []


def _guess_vendor(matchid):
    for prefix, vendor in VENDOR_BY_PREFIX.items():
        if str(matchid).startswith(prefix):
            return vendor
    return "mi"


# ---------------------------------------------------------------- 发射 / 接收
def to_lirc_text(timings):
    """微秒交替数组 -> ir-ctl 可读的 pulse/space 文本"""
    lines = []
    for i, us in enumerate(timings):
        if us <= 0:
            continue
        lines.append("%s %d" % ("pulse" if i % 2 == 0 else "space", us))
    # 结尾 space 无意义，去掉避免 ir-ctl warning
    if lines and lines[-1].startswith("space"):
        lines.pop()
    return "\n".join(lines) + "\n"


def transmit(frequency, timings, device=DEV_TX, repeat=1):
    """统一走已实机验证的 LIRC PULSE 直写，避免每次启动 ir-ctl 和临时文件。"""
    from irlearn import send_pulses       # 延迟导入，保留 miir 独立命令行用法

    for i in range(max(1, repeat)):
        send_pulses(timings, carrier=frequency or 38000, device=device)
        if i + 1 < max(1, repeat):
            time.sleep(0.05)
    return True


def send(matchid, key, vendor=None, device=DEV_TX, repeat=1):
    freq, timings = timing(matchid, key, vendor)
    transmit(freq, timings, device, repeat)
    return freq, len(timings), sum(timings) / 1000.0


def listen(seconds=5, device=DEV_RX):
    """录一段红外原始波形，返回 ir-ctl 的 mode2 输出行"""
    proc = subprocess.run(
        ["ir-ctl", "-d", device, "--mode2", "-r"],
        capture_output=True,
        timeout=seconds,
    )
    return proc.stdout.decode("utf-8", "replace").splitlines()


# ---------------------------------------------------------------- CLI
def _print_table(rows, headers):
    widths = [len(h) for h in headers]
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(str(c)))
    print("  " + "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)))
    print("  " + "  ".join("-" * w for w in widths))
    for r in rows:
        print("  " + "  ".join(str(c).ljust(widths[i]) for i, c in enumerate(r)))


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 1
    cmd = argv[1]

    if cmd == "devices":
        rows = [(d["deviceid"], d["name"]) for d in devices()]
        _print_table([(r[0], tr(r[1])) for r in rows], ["id", tr("设备")])
        return 0

    if cmd == "brands":
        devid = int(argv[2])
        kw = argv[3] if len(argv) > 3 else None
        items = brands(devid)
        if kw:
            items = [b for b in items if kw in b["name"]]
        _print_table([(b["brandid"], tr(b["name"])) for b in items], ["brandid", tr("品牌")])
        print(tr("  共 %d 条") % len(items))
        return 0

    if cmd == "models":
        devid, brandid = int(argv[2]), int(argv[3])
        items = models(devid, brandid)
        _print_table([(m["id"], m["vendor"], m["name"]) for m in items], ["matchid", "vendor", tr("型号")])
        return 0

    if cmd == "keys":
        mid = argv[2]
        vendor = argv[3] if len(argv) > 3 else None
        r = remote(mid, vendor)
        print(tr("型号 %s  vendor=%s  载波 %d Hz  type=%s") % (
            r["id"], r["vendor"], r["frequency"], r["type"]))
        print(tr("按键(%d)：%s") % (len(r["keys"]), ", ".join(r["keys"])))
        return 0

    if cmd == "code":
        mid, key = argv[2], argv[3]
        vendor = argv[4] if len(argv) > 4 else None
        freq, arr = timing(mid, key, vendor)
        print(tr("载波 %d Hz, %d 段, 总时长 %.1f ms") % (freq, len(arr), sum(arr) / 1000))
        print(tr("前 16:"), arr[:16])
        print(tr("末 6 :"), arr[-6:])
        return 0

    if cmd == "send":
        mid, key = argv[2], argv[3]
        vendor = argv[4] if len(argv) > 4 else None
        freq, n, ms = send(mid, key, vendor)
        print(tr("✅ 已发射 %s/%s：%d Hz, %d 段, %.1f ms") % (mid, key, freq, n, ms))
        return 0

    if cmd == "raw":
        path = argv[2]
        freq = int(argv[3]) if len(argv) > 3 else 38000
        with open(path, encoding="utf-8") as f:
            arr = [int(x) for x in f.read().split()]
        transmit(freq, arr)
        print(tr("✅ 已发射 raw：%d 段") % len(arr))
        return 0

    if cmd == "listen":
        secs = int(argv[2]) if len(argv) > 2 else 5
        lines = listen(secs)
        print(tr("收到 %d 行") % len(lines))
        for ln in lines[:40]:
            print("  ", ln)
        return 0

    print(tr("未知命令: %s") % cmd)
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
