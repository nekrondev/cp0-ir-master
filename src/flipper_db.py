#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline search in the Flipper-IRDB collection (CC0).

The collection stays zipped; an SQLite index maps every signal to the remotes
containing it. Recorded and stored signals are reduced to the same key: the bit
pattern of the first frame, whatever the exact timings are. The collection
holds the same code as `parsed` and as `raw`, so both run through the same
reduction.
"""

import glob
import hashlib
import os
import shutil
import sqlite3
import tempfile
import threading
import urllib.request
import zipfile

import flipper_ir
from i18n import tr

URL = "https://github.com/Lucaslhm/Flipper-IRDB/archive/refs/heads/main.zip"
ZIP_PATTERN = "Flipper-IRDB*.zip"
SCHEMA = 2
FRAME_GAP = 7500        # longer than any header space, shorter than any pause
MIN_FRAME = 9
HEADER_TOLERANCE = 0.3


def label(path):
    """Readable remote name from its place in the collection."""
    parts = path.split("/")
    parts = parts[1:] if parts[0].lower().startswith("flipper-irdb") else parts
    stem, folders = os.path.splitext(parts[-1])[0], parts[:-1]
    brand = folders[-1] if len(folders) > 1 else ""
    if folders[:2] == ["_Converted_", "CSV"] and len(folders) >= 5:
        # _Converted_/CSV/Y/Yamaha/DVD_Receiver/120_-1.ir: the file name is only a number
        brand, stem = folders[3], folders[4]
    if brand and brand.lower() != "unknown" and brand.lower() not in stem.lower():
        stem = "%s %s" % (brand, stem)
    return " ".join(stem.replace("_", " ").split())


class Cancelled(Exception):
    pass


# ---------------------------------------------------------------- signal -> key

def _first_frame(wave):
    start = 0
    for i in range(1, len(wave), 2):
        if wave[i] >= FRAME_GAP:
            if i - start >= MIN_FRAME:
                return wave[start:i]
            start = i + 1
    frame = wave[start:]
    if len(frame) % 2 == 0:
        frame = frame[:-1]
    return frame if len(frame) >= MIN_FRAME else ()


def _half_bits(frame, unit):
    """One level per half bit, or None if a duration is not a multiple of unit."""
    out, level = [], 1
    for us in frame:
        n = int(us / unit + 0.5)
        if not 1 <= n <= 3 or abs(us - n * unit) > 0.42 * unit:
            return None
        out += [level] * n
        level ^= 1
    return out


def _rc5(frame):
    """Field bit, address and command without the toggle bit."""
    if max(frame) > 2300 or min(frame) < 500:
        return None
    half = _half_bits(frame, 888.0)
    if half is None:
        return None
    half = [0] + half
    if len(half) == 27:
        half.append(0)
    if len(half) != 28:
        return None
    bits = []
    for a, b in zip(half[::2], half[1::2]):
        if a == b:
            return None
        bits.append(b)
    return ("rc5", tuple(bits[:2] + bits[3:]))


def _rc6(frame):
    if not (2100 <= frame[0] <= 3200 and 600 <= frame[1] <= 1150):
        return None
    half = _half_bits(frame[2:], 444.0)
    if half is None or len(half) < 20:
        return None
    if len(half) % 2:
        half.append(0)
    bits = []
    for pos in range(0, 8, 2):
        if half[pos] == half[pos + 1]:
            return None
        bits.append(half[pos])
    for pos in range(12, len(half) - 1, 2):         # 8..11 is the toggle bit
        if half[pos] == half[pos + 1]:
            return None
        bits.append(half[pos])
    if bits[:4] == [1, 1, 1, 0] and len(bits) == 36:
        bits[4 + 16] = 0                            # RC6-6-32: toggle inside the data
    return ("rc6", tuple(bits))


def _levels(values):
    """Short/long class per duration; None when they do not form clear groups."""
    ordered = sorted(values)
    limits = [(a + b) / 2.0 for a, b in zip(ordered, ordered[1:]) if b > a * 1.35 and b - a > 120]
    if len(limits) > 3:
        return None
    return [sum(v > limit for limit in limits) for v in values]


def signature(wave):
    """(64-bit key, header mark, header space) of a signal, or None."""
    frame = _first_frame(wave)
    if not frame:
        return None
    code = _rc6(frame) or _rc5(frame)
    mark = space = 0
    if code is None:
        body = frame
        ordered = sorted(frame[::2])
        if frame[0] > 1.8 * ordered[len(ordered) // 2] and frame[0] > 1700:
            mark, space = frame[0], frame[1]
            body = frame[2:]
        marks, spaces = _levels(body[::2]), _levels(body[1::2])
        if marks is None or spaces is None or not (any(marks) or any(spaces)):
            return None
        code = ("pulse", bytes(marks), bytes(spaces))
    digest = hashlib.blake2b(repr(code).encode(), digest_size=8).digest()
    return int.from_bytes(digest, "little", signed=True), mark, space


def _same_header(a, b):
    return abs(a - b) <= HEADER_TOLERANCE * max(a, b)


def matches(code, codes):
    """Whether a signal signature equals one of the recorded ones."""
    return code is not None and any(
        code[0] == c[0] and _same_header(code[1], c[1]) and _same_header(code[2], c[2]) for c in codes)


# Publishing a new version and cancelling an installation exclude each other:
# once cancel() returns, that installation can no longer replace the database.
_PUBLISH = threading.Lock()


def cancel(stop):
    with _PUBLISH:
        stop.set()


class Database:
    """The collection and its index, one folder per version.

    `current` names the live version. An installation fills a new folder and
    then switches `current` atomically, so the ZIP and the index always belong
    together and the previous pair stays in use until the new one is complete.
    """

    ZIP = "flipper-irdb.zip"
    INDEX = "flipper-irdb.sqlite"

    def __init__(self, folder):
        self.folder = folder
        self.pointer = os.path.join(folder, "current")

    # -- state
    def version(self):
        """Name of the live version, or None."""
        try:
            with open(self.pointer, encoding="utf-8") as fh:
                name = fh.read().strip()
        except OSError:
            return None
        return name if name and os.sep not in name and not name.startswith(".") else None

    def _paths(self, version):
        base = os.path.join(self.folder, version)
        return os.path.join(base, self.ZIP), os.path.join(base, self.INDEX)

    @staticmethod
    def _connect(index_path):
        # read only: never create an empty index in place of a missing one
        uri = "file:%s?mode=ro" % urllib.request.pathname2url(index_path)
        return sqlite3.connect(uri, uri=True, factory=_Connection)

    def _open(self, version=None):
        version = version or self.version()
        if version is None:
            raise ValueError(tr("数据库未安装"))
        return self._connect(self._paths(version)[1])

    def ready(self):
        version = self.version()
        if version is None or not os.path.isfile(self._paths(version)[0]):
            return False
        try:
            with self._open(version) as db:
                schema = dict(db.execute("SELECT key, value FROM meta")).get("schema")
                return schema == str(SCHEMA) and db.execute("SELECT count(*) FROM files").fetchone()[0] > 0
        except sqlite3.Error:
            return False

    def info(self):
        with self._open() as db:
            return db.execute("SELECT count(*), sum(keys) FROM files").fetchone()

    # -- installation
    @staticmethod
    def find_zip(extra=()):
        """A collection the user copied to the device."""
        home = os.path.expanduser("~")
        for folder in [home, os.path.join(home, "Downloads"), *extra]:
            hits = sorted(glob.glob(os.path.join(glob.escape(folder), ZIP_PATTERN)),
                          key=os.path.getmtime)
            if hits:
                return hits[-1]
        return None

    def _tidy(self, keep):
        """Remove versions that are not live: replaced, cancelled or cut off by a power loss."""
        try:
            entries = os.listdir(self.folder)
        except OSError:
            return
        for name in entries:
            path = os.path.join(self.folder, name)
            if name in keep or name == "current":
                continue
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
            else:                                        # earlier layout and broken pointer files
                try:
                    os.remove(path)
                except OSError:
                    pass

    def install(self, source=None, progress=None, stop=None):
        """Copy or download the collection, index it and make it the live version.

        Raises Cancelled once cancel(stop) was called, before or during the
        installation; the live version is then left as it was, as on any error.
        """
        stop = stop or threading.Event()
        os.makedirs(self.folder, exist_ok=True)
        old = self.version()
        self._tidy({old})
        version = os.path.basename(tempfile.mkdtemp(prefix="v", dir=self.folder))
        zip_path, index_path = self._paths(version)
        try:
            with open(zip_path, "wb") as out:
                self._fetch(source, out, progress, stop)
            self._build(zip_path, index_path, progress, stop)
            with _PUBLISH:
                if stop.is_set():
                    raise Cancelled()
                fd, tmp = tempfile.mkstemp(prefix=".current-", dir=self.folder)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(version)
                        fh.flush()
                        os.fsync(fh.fileno())
                    os.replace(tmp, self.pointer)
                finally:
                    if os.path.exists(tmp):
                        os.remove(tmp)
        except BaseException:
            shutil.rmtree(os.path.join(self.folder, version), ignore_errors=True)
            raise
        self._tidy({version})

    @staticmethod
    def _fetch(source, out, progress, stop):
        if source:
            stream = open(source, "rb")
        else:
            request = urllib.request.Request(URL, headers={"user-agent": "cp0-ir-master"})
            stream = urllib.request.urlopen(request, timeout=30)
        done = 0
        with stream:
            while True:
                if stop.is_set():
                    raise Cancelled()
                block = stream.read(256 * 1024)
                if not block:
                    break
                out.write(block)
                done += len(block)
                if progress:
                    progress("fetch", done / 1e6)

    @staticmethod
    def _build(zip_path, index_path, progress, stop):
        with zipfile.ZipFile(zip_path) as archive, sqlite3.connect(index_path, factory=_Connection) as db:
            db.executescript("""
                PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;
                CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE files(id INTEGER PRIMARY KEY, path TEXT, keys INTEGER, content INTEGER);
                CREATE TABLE signals(code INTEGER, file INTEGER, mark INTEGER, space INTEGER,
                                     PRIMARY KEY(code, file, mark, space)) WITHOUT ROWID;
            """)
            names = sorted(n for n in archive.namelist() if n.lower().endswith(".ir"))
            rows, cache = [], {}
            for number, name in enumerate(names, 1):
                if stop.is_set():
                    raise Cancelled()
                if progress and number % 25 == 0:
                    progress("index", 100.0 * number / len(names))
                if archive.getinfo(name).file_size > flipper_ir.MAX_BYTES:
                    continue
                text = archive.read(name).decode("utf-8", "replace")
                if not flipper_ir.is_ir_file(text):
                    continue
                # exactly the signals the import accepts
                signals = list(flipper_ir.usable_signals(text, cache))
                codes = {signature(sig[2]) for sig in signals} - {None}
                if not codes:
                    continue
                content = hashlib.blake2b(repr(sorted(codes)).encode(), digest_size=8)
                db.execute("INSERT INTO files VALUES(?,?,?,?)", (
                    number, name, min(len(signals), flipper_ir.MAX_KEYS),
                    int.from_bytes(content.digest(), "little", signed=True)))
                rows += [(c, number, m, s) for c, m, s in codes]
            if not rows:
                raise ValueError(tr("压缩包里没有可用的遥控器"))
            rows.sort()
            db.executemany("INSERT INTO signals VALUES(?,?,?,?)", rows)
            db.execute("INSERT INTO meta VALUES('schema',?)", (str(SCHEMA),))
            db.commit()

    # -- search
    def search(self, codes):
        """Remotes containing the recorded signals, best first.

        codes: signature() results. Returns [{"path", "hits", "keys", "version"}];
        keys is what an import keeps. Remotes with identical content are listed once.
        """
        version = self.version()
        hits, files = {}, {}
        with self._open(version) as db:
            for n, (code, mark, space) in enumerate(codes):
                for row in db.execute(
                        "SELECT s.mark, s.space, f.id, f.path, f.keys, f.content FROM signals s "
                        "JOIN files f ON f.id = s.file WHERE s.code = ?", (code,)):
                    if _same_header(row[0], mark) and _same_header(row[1], space):
                        hits.setdefault(row[2], set()).add(n)
                        files[row[2]] = row[3:]
        best = {}
        for fid, found in hits.items():
            path, keys, content = files[fid]
            # converted duplicates last, then the more complete remote first
            rank = (-len(found), "/_Converted_/" in path, -keys, path)
            if content not in best or rank < best[content][0]:
                best[content] = (rank, {"path": path, "hits": len(found), "keys": keys, "version": version})
        return [entry for _rank, entry in sorted(best.values(), key=lambda item: item[0])]

    def load(self, path, version, codes=()):
        """Import data of a search result; keys matching codes are kept within the key limit."""
        if version != self.version():
            raise ValueError(tr("数据库已更新 · 请重新识别"))
        with zipfile.ZipFile(self._paths(version)[0]) as archive:
            if archive.getinfo(path).file_size > flipper_ir.MAX_BYTES:
                raise ValueError(tr("文件太大"))
            text = archive.read(path).decode("utf-8", "replace")
        data = flipper_ir.parse(text, path, keep=lambda wave: matches(signature(wave), codes))
        data["title"] = label(path)[:32].strip() or data["title"]
        return data


class _Connection(sqlite3.Connection):
    def __exit__(self, *exc):
        self.close()
