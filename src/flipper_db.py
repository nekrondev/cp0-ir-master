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
import sqlite3
import tempfile
import time
import urllib.request
import zipfile

import flipper_ir
from i18n import tr

URL = "https://github.com/Lucaslhm/Flipper-IRDB/archive/refs/heads/main.zip"
ZIP_PATTERN = "Flipper-IRDB*.zip"
SCHEMA = 1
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


# ---------------------------------------------------------------- database

class Database:
    def __init__(self, folder):
        self.folder = folder
        self.zip_path = os.path.join(folder, "flipper-irdb.zip")
        self.index_path = os.path.join(folder, "flipper-irdb.sqlite")

    # -- state
    def ready(self):
        if not (os.path.exists(self.zip_path) and os.path.exists(self.index_path)):
            return False
        try:
            with self._open() as db:
                return dict(db.execute("SELECT key, value FROM meta")).get("schema") == str(SCHEMA)
        except sqlite3.Error:
            return False

    def _open(self):
        return _Connection(self.index_path)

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

    def install(self, source=None, progress=None, stop=None):
        """Copy or download the collection and build the index; the old one stays until done."""
        os.makedirs(self.folder, exist_ok=True)
        for left in glob.glob(os.path.join(glob.escape(self.folder), ".irdb-*")):
            if time.time() - os.path.getmtime(left) > 3600:     # power loss during an install
                os.remove(left)
        fd, tmp_zip = tempfile.mkstemp(prefix=".irdb-", suffix=".zip", dir=self.folder)
        tmp_index = tmp_zip[:-4] + ".sqlite"
        try:
            with os.fdopen(fd, "wb") as out:
                self._fetch(source, out, progress, stop)
            self._build(tmp_zip, tmp_index, progress, stop)
            os.replace(tmp_index, self.index_path)
            os.replace(tmp_zip, self.zip_path)
        finally:
            for path in (tmp_zip, tmp_index):
                if os.path.exists(path):
                    os.remove(path)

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
                if stop is not None and stop.is_set():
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
        with zipfile.ZipFile(zip_path) as archive, _Connection(index_path) as db:
            db.executescript("""
                PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;
                CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE files(id INTEGER PRIMARY KEY, path TEXT, keys INTEGER, content INTEGER);
                CREATE TABLE signals(code INTEGER, file INTEGER, mark INTEGER, space INTEGER,
                                     PRIMARY KEY(code, file, mark, space)) WITHOUT ROWID;
            """)
            names = sorted(n for n in archive.namelist() if n.lower().endswith(".ir"))
            if not names:
                raise ValueError(tr("压缩包里没有 .ir 文件"))
            rows, cache = [], {}
            for number, name in enumerate(names, 1):
                if stop is not None and stop.is_set():
                    raise Cancelled()
                if archive.getinfo(name).file_size > flipper_ir.MAX_BYTES:
                    continue
                codes = set()
                text = archive.read(name).decode("utf-8", "replace")
                for record in flipper_ir._records(text):
                    code = _record_signature(record, cache)
                    if code:
                        codes.add(code)
                if codes:
                    content = hashlib.blake2b(repr(sorted(c[0] for c in codes)).encode(), digest_size=8)
                    db.execute("INSERT INTO files VALUES(?,?,?,?)", (
                        number, name, len(codes), int.from_bytes(content.digest(), "little", signed=True)))
                    rows += [(c, number, m, s) for c, m, s in codes]
                if progress and number % 25 == 0:
                    progress("index", 100.0 * number / len(names))
            rows.sort()
            db.executemany("INSERT INTO signals VALUES(?,?,?,?)", rows)
            db.execute("INSERT INTO meta VALUES('schema',?)", (str(SCHEMA),))
            db.commit()

    # -- search
    def search(self, codes):
        """Remotes containing the recorded signals, best first.

        codes: signature() results. Returns [{"path", "hits", "keys"}]; remotes
        with identical content are listed once.
        """
        hits, files = {}, {}
        with self._open() as db:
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
                best[content] = (rank, {"path": path, "hits": len(found), "keys": keys})
        return [entry for _rank, entry in sorted(best.values(), key=lambda item: item[0])]

    def load(self, path):
        with zipfile.ZipFile(self.zip_path) as archive:
            data = flipper_ir.parse(archive.read(path).decode("utf-8", "replace"), path)
        data["title"] = label(path)[:32].strip() or data["title"]
        return data


class _Connection(sqlite3.Connection):
    def __exit__(self, *exc):
        self.close()


def _record_signature(record, cache):
    parsed = record.get("type", "").lower() == "parsed"
    key = (record.get("protocol"), record.get("address"), record.get("command")) if parsed else None
    if parsed and key in cache:
        return cache[key]
    try:
        code = signature(flipper_ir.signal(record)[1])
    except (KeyError, ValueError):
        code = None
    if parsed:
        cache[key] = code
    return code
