"""WeChat 4.x encrypted image (.dat) decoding.

WeChat 4.x stores chat images under
    <wechat_root>/msg/attach/<md5(chat)>/<YYYY-MM>/Img/<md5>[_t|_h].dat
Since 2025-08 most of them use the "V2" container:

    [6B magic 07 08 56 32 08 07][u32le aes_size][u32le xor_size][1B pad]
    [AES-128-ECB(aes_size)][gap/raw bytes][xor_size bytes XOR'ed with xor_key]

The AES key is per account and can be derived offline from WeChat's kvcomm
cache without touching process memory:

    uin      = number in <Documents>/app_data/net*/kvcomm/key_<uin>_*.statistic
    aes_key  = md5(str(uin) + wxid)[:16]          (16 ASCII bytes)
    xor_key  = uin & 0xFF

There may be several wxid spellings (with/without the _abcd suffix); every
candidate is validated by decrypting the first AES block of a real V2 file to a
known image magic.  The verified key is cached in <work_dir>/image_key.json
(mode 0600) because WeChat rotates the kvcomm statistic files.

Decrypted payloads are JPEG/PNG/GIF/WebP/BMP, or WeChat's private "wxgf"
wrapper around an HEVC bitstream. wxgf is wrapped into a minimal HEIC container
and converted with macOS `sips` (pure standard library + Pillow otherwise, so
it runs inside the bundled runtime which has no pycryptodome).

wxgf/HEIC conversion follows the approach of BoXu1225/wechat-decrypt-export
(image_decode.py); key derivation follows liusheng22/wxkit and weflow-cli.
All reads of the WeChat container are read-only; decoded output is written to
<work_dir>/decoded/<sha[:2]>/<sha>.<ext> with private permissions.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

V1_MAGIC = b"\x07\x08V1\x08\x07"
V2_MAGIC = b"\x07\x08V2\x08\x07"
V1_AES_KEY = b"cfcd208495d565ef"  # md5("0")[:16], fixed for V1 files

IMAGE_MAGICS = [
    (b"\xff\xd8\xff", "jpg"),
    (b"\x89PNG", "png"),
    (b"GIF8", "gif"),
    (b"RIFF", "webp"),
    (b"BM", "bmp"),
    (b"wxgf", "wxgf"),
]

DECODER_VERSION = 1


class MediaError(Exception):
    pass


class MediaKeyError(MediaError):
    pass


# --------------------------------------------------------------------------
# Pure-python AES-128 decryption (only the first ~1 KB of each .dat is AES)
# --------------------------------------------------------------------------

_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76"
    "ca82c97dfa5947f0add4a2af9ca472c0"
    "b7fd9326363ff7cc34a5e5f171d83115"
    "04c723c31896059a071280e2eb27b275"
    "09832c1a1b6e5aa0523bd6b329e32f84"
    "53d100ed20fcb15b6acbbe394a4c58cf"
    "d0efaafb434d338545f9027f503c9fa8"
    "51a3408f929d38f5bcb6da2110fff3d2"
    "cd0c13ec5f974417c4a77e3d645d1973"
    "60814fdc222a908846eeb814de5e0bdb"
    "e0323a0a4906245cc2d3ac629195e479"
    "e7c8376d8dd54ea96c56f4ea657aae08"
    "ba78252e1ca6b4c6e8dd741f4bbd8b8a"
    "703eb5664803f60e613557b986c11d9e"
    "e1f8981169d98e949b1e87e9ce5528df"
    "8ca1890dbfe6426841992d0fb054bb16"
)
_INV_SBOX = bytearray(256)
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i
_INV_SBOX = bytes(_INV_SBOX)


def _xtime(a: int) -> int:
    a <<= 1
    if a & 0x100:
        a ^= 0x11B
    return a & 0xFF


def _gmul(a: int, b: int) -> int:
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        a = _xtime(a)
        b >>= 1
    return p


_MUL = {c: bytes(_gmul(c, x) for x in range(256)) for c in (9, 11, 13, 14)}


def _expand_key(key: bytes) -> list[bytes]:
    if len(key) != 16:
        raise MediaKeyError("AES-128 key must be 16 bytes")
    w = [list(key[4 * i:4 * i + 4]) for i in range(4)]
    rcon = 1
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = t[1:] + t[:1]
            t = [_SBOX[x] for x in t]
            t[0] ^= rcon
            rcon = _xtime(rcon)
        w.append([w[i - 4][j] ^ t[j] for j in range(4)])
    return [bytes(b for word in w[4 * r:4 * r + 4] for b in word) for r in range(11)]


def _decrypt_block(block: bytes, rks: list[bytes]) -> bytes:
    s = [block[i] ^ rks[10][i] for i in range(16)]
    inv = _INV_SBOX
    m9, m11, m13, m14 = _MUL[9], _MUL[11], _MUL[13], _MUL[14]
    for rnd in range(9, 0, -1):
        # InvShiftRows (state is column-major: index = row + 4*col)
        t = [0] * 16
        for r in range(4):
            for c in range(4):
                t[r + 4 * c] = s[r + 4 * ((c - r) & 3)]
        # InvSubBytes + AddRoundKey
        rk = rks[rnd]
        s = [inv[t[i]] ^ rk[i] for i in range(16)]
        # InvMixColumns
        u = [0] * 16
        for c in range(4):
            a0, a1, a2, a3 = s[4 * c], s[4 * c + 1], s[4 * c + 2], s[4 * c + 3]
            u[4 * c] = m14[a0] ^ m11[a1] ^ m13[a2] ^ m9[a3]
            u[4 * c + 1] = m9[a0] ^ m14[a1] ^ m11[a2] ^ m13[a3]
            u[4 * c + 2] = m13[a0] ^ m9[a1] ^ m14[a2] ^ m11[a3]
            u[4 * c + 3] = m11[a0] ^ m13[a1] ^ m9[a2] ^ m14[a3]
        s = u
    # final round
    t = [0] * 16
    for r in range(4):
        for c in range(4):
            t[r + 4 * c] = s[r + 4 * ((c - r) & 3)]
    rk = rks[0]
    return bytes(inv[t[i]] ^ rk[i] for i in range(16))


def aes128_ecb_decrypt(data: bytes, key: bytes) -> bytes:
    if len(data) % 16:
        raise MediaError("AES ciphertext length is not a multiple of 16")
    rks = _expand_key(key)
    return b"".join(_decrypt_block(data[i:i + 16], rks) for i in range(0, len(data), 16))


def detect_magic(data: bytes) -> str | None:
    for magic, ext in IMAGE_MAGICS:
        if data.startswith(magic):
            if ext == "webp" and data[8:12] != b"WEBP":
                continue
            return ext
    return None


# --------------------------------------------------------------------------
# wxgf (HEVC wrapper) -> HEIC -> JPEG/PNG through macOS sips
# --------------------------------------------------------------------------

def _split_annexb(stream: bytes) -> list[bytes]:
    starts = [m.start() for m in re.finditer(b"\x00\x00\x01", stream)]
    nals = []
    for i, s in enumerate(starts):
        begin = s + 3
        end = starts[i + 1] if i + 1 < len(starts) else len(stream)
        nal = stream[begin:end]
        if i + 1 < len(starts):
            nal = nal.rstrip(b"\x00") if nal.endswith(b"\x00") else nal
        if nal:
            nals.append(nal)
    return nals


def _wxgf_partitions(data: bytes) -> list[bytes]:
    parts = []
    for m in re.finditer(b"\x00\x00\x00\x01\x40\x01", data):
        pos = m.start()
        if pos < 4:
            continue
        length = struct.unpack(">I", data[pos - 4:pos])[0]
        if 0 < length <= len(data) - pos:
            parts.append(data[pos:pos + length])
    if not parts:
        i = data.find(b"\x00\x00\x00\x01\x40\x01")
        if i < 0:
            raise MediaError("wxgf: no HEVC stream found")
        parts.append(data[i:])
    return parts


def _unescape_rbsp(nal: bytes) -> bytes:
    return re.sub(b"\x00\x00\x03", b"\x00\x00", nal)


class _BitReader:
    def __init__(self, data: bytes):
        self.data, self.pos = data, 0

    def u(self, n: int) -> int:
        v = 0
        for _ in range(n):
            byte = self.data[self.pos >> 3]
            v = (v << 1) | ((byte >> (7 - (self.pos & 7))) & 1)
            self.pos += 1
        return v

    def ue(self) -> int:
        zeros = 0
        while self.u(1) == 0:
            zeros += 1
            if zeros > 31:
                raise MediaError("bad exp-golomb in SPS")
        return (1 << zeros) - 1 + self.u(zeros)


def _parse_sps(sps_nal: bytes) -> dict[str, Any]:
    rbsp = _unescape_rbsp(sps_nal)[2:]
    r = _BitReader(rbsp)
    r.u(4)
    max_sub_layers_minus1 = r.u(3)
    r.u(1)
    ptl = rbsp[1:13]
    r.u(96)
    sub_prof, sub_lvl = [], []
    for _ in range(max_sub_layers_minus1):
        sub_prof.append(r.u(1))
        sub_lvl.append(r.u(1))
    if max_sub_layers_minus1 > 0:
        for _ in range(max_sub_layers_minus1, 8):
            r.u(2)
    for i in range(max_sub_layers_minus1):
        if sub_prof[i]:
            r.u(88)
        if sub_lvl[i]:
            r.u(8)
    r.ue()
    chroma = r.ue()
    if chroma == 3:
        r.u(1)
    width, height = r.ue(), r.ue()
    if r.u(1):
        left, right, top, bottom = r.ue(), r.ue(), r.ue(), r.ue()
        sub_w = 2 if chroma in (1, 2) else 1
        sub_h = 2 if chroma == 1 else 1
        width -= sub_w * (left + right)
        height -= sub_h * (top + bottom)
    bd_luma, bd_chroma = r.ue(), r.ue()
    return {"ptl": ptl, "chroma": chroma, "width": width, "height": height,
            "bd_luma": bd_luma, "bd_chroma": bd_chroma,
            "max_sub_layers_minus1": max_sub_layers_minus1}


def _box(typ: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + typ + payload


def _fullbox(typ: bytes, version: int, flags: int, payload: bytes) -> bytes:
    return _box(typ, struct.pack(">I", (version << 24) | flags) + payload)


def _hevc_item(stream: bytes) -> tuple[bytes, dict[str, Any], bytes]:
    nals = _split_annexb(stream)
    ps: dict[int, list[bytes]] = {32: [], 33: [], 34: []}
    vcl = []
    for n in nals:
        t = (n[0] >> 1) & 0x3F
        if t in ps:
            ps[t].append(n)
        elif t < 32:
            if vcl and (n[2] & 0x80):
                break
            vcl.append(n)
    if not (ps[32] and ps[33] and ps[34] and vcl):
        raise MediaError("wxgf: incomplete HEVC stream")
    sps = _parse_sps(ps[33][0])
    hvcc = bytes([1]) + sps["ptl"]
    hvcc += struct.pack(">HBBBBH", 0xF000, 0xFC, 0xFC | sps["chroma"],
                        0xF8 | sps["bd_luma"], 0xF8 | sps["bd_chroma"], 0)
    hvcc += bytes([((sps["max_sub_layers_minus1"] + 1) << 3) | 0x04 | 0x03, 3])
    for t in (32, 33, 34):
        hvcc += bytes([0x80 | t]) + struct.pack(">H", len(ps[t]))
        for n in ps[t]:
            hvcc += struct.pack(">H", len(n)) + n
    data = b"".join(struct.pack(">I", len(n)) + n for n in vcl)
    return hvcc, sps, data


HEVC_ALPHA_URN = b"urn:mpeg:hevc:2015:auxid:1"


def hevc_to_heic(stream: bytes, alpha: bytes | None = None) -> bytes:
    hvcc, sps, color = _hevc_item(stream)
    items = [(hvcc, sps, color)]
    if alpha is not None:
        items.append(_hevc_item(alpha))

    ftyp = _box(b"ftyp", b"heic" + struct.pack(">I", 0) + b"mif1heic")
    hdlr = _fullbox(b"hdlr", 0, 0, b"\0" * 4 + b"pict" + b"\0" * 12 + b"\0")
    pitm = _fullbox(b"pitm", 0, 0, struct.pack(">H", 1))
    infes = b"".join(_fullbox(b"infe", 2, 0, struct.pack(">HH", i + 1, 0) + b"hvc1" + b"\0")
                     for i in range(len(items)))
    iinf = _fullbox(b"iinf", 0, 0, struct.pack(">H", len(items)) + infes)
    props = _box(b"hvcC", hvcc) + _fullbox(b"ispe", 0, 0, struct.pack(
        ">II", sps["width"], sps["height"]))
    assoc = [(1, [0x81, 0x02])]
    iref = b""
    if alpha is not None:
        a_hvcc, a_sps, _ = items[1]
        props += _box(b"hvcC", a_hvcc)
        props += _fullbox(b"ispe", 0, 0, struct.pack(">II", a_sps["width"], a_sps["height"]))
        props += _fullbox(b"auxC", 0, 0, HEVC_ALPHA_URN + b"\0")
        assoc.append((2, [0x83, 0x04, 0x85]))
        iref = _fullbox(b"iref", 0, 0, _box(b"auxl", struct.pack(">HHH", 2, 1, 1)))
    ipma = _fullbox(b"ipma", 0, 0, struct.pack(">I", len(assoc)) + b"".join(
        struct.pack(">HB", item_id, len(a)) + bytes(a) for item_id, a in assoc))
    iprp = _box(b"iprp", _box(b"ipco", props) + ipma)
    mdat_payload = b"".join(it[2] for it in items)

    def build(offset: int) -> bytes:
        locs = b""
        for i, it in enumerate(items):
            locs += struct.pack(">HHHII", i + 1, 0, 1, offset, len(it[2]))
            offset += len(it[2])
        iloc = _fullbox(b"iloc", 0, 0, bytes([0x44, 0x00]) +
                        struct.pack(">H", len(items)) + locs)
        meta = _fullbox(b"meta", 0, 0, hdlr + pitm + iloc + iinf + iref + iprp)
        return ftyp + meta

    head = build(0)
    head = build(len(head) + 8)
    return head + _box(b"mdat", mdat_payload)


def _hevc_is_monochrome(stream: bytes) -> bool:
    for n in _split_annexb(stream):
        if (n[0] >> 1) & 0x3F == 33:
            return _parse_sps(n)["chroma"] == 0
    return False


def wxgf_streams(data: bytes) -> tuple[bytes, bytes | None]:
    parts = _wxgf_partitions(data)
    color = max(parts, key=len)
    if len(parts) < 2:
        return color, None
    mono = [p for p in parts if p is not color and _hevc_is_monochrome(p)]
    if not mono or _hevc_is_monochrome(color):
        return color, None
    try:
        c_sps = _parse_sps(next(n for n in _split_annexb(color) if (n[0] >> 1) & 0x3F == 33))
        a_sps = _parse_sps(next(n for n in _split_annexb(mono[0]) if (n[0] >> 1) & 0x3F == 33))
    except (StopIteration, MediaError, IndexError):
        return color, None
    if (c_sps["width"], c_sps["height"]) != (a_sps["width"], a_sps["height"]):
        return color, None
    return color, mono[0]


def wxgf_convert(payload: bytes, timeout: int = 60) -> tuple[bytes, str]:
    """Convert a wxgf payload to (image bytes, 'jpg'|'png') using HEIC + sips."""
    sips = shutil.which("sips") or "/usr/bin/sips"
    if not os.path.exists(sips):
        raise MediaError("sips not found; cannot convert wxgf")
    color, alpha = wxgf_streams(payload)
    attempts = [("png", alpha), ("jpg", None)] if alpha is not None else [("jpg", None)]
    last = None
    for fmt, a in attempts:
        try:
            heic = hevc_to_heic(color, a)
            with tempfile.TemporaryDirectory(prefix="wxmedia-") as td:
                src = os.path.join(td, "in.heic")
                dst = os.path.join(td, "out." + fmt)
                with open(src, "wb") as fh:
                    fh.write(heic)
                r = subprocess.run([sips, "-s", "format", "jpeg" if fmt == "jpg" else "png",
                                    src, "--out", dst],
                                   capture_output=True, timeout=timeout, check=False)
                if r.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0:
                    return Path(dst).read_bytes(), fmt
                last = (r.stderr or b"")[:200]
        except Exception as exc:  # noqa: BLE001 - try the fallback
            last = str(exc)[:200]
    raise MediaError(f"wxgf conversion failed: {last}")


# --------------------------------------------------------------------------
# V2 decryption + key discovery/cache + decoded cache
# --------------------------------------------------------------------------

def decrypt_v2_bytes(data: bytes, aes_key: bytes, xor_key: int) -> tuple[bytes, str, str]:
    """Return (payload, source_magic, final_ext) without writing any cache."""
    if data[:6] == V1_MAGIC:
        aes_key = V1_AES_KEY
    elif data[:6] != V2_MAGIC:
        raise MediaError("not a V1/V2 .dat container")
    if len(data) < 15:
        raise MediaError("file too short")
    aes_size, xor_size = struct.unpack_from("<II", data, 6)
    if aes_size <= 0 or aes_size % 16 or xor_size < 0:
        raise MediaError("invalid V2 header sizes")
    gap = len(data) - 15 - aes_size - xor_size
    if gap < 0:
        raise MediaError("V2 header sizes exceed file length")
    # Layout (verified on main/thumb/HD files, 2026-12 WeChat 4.2):
    # [AES-ECB(aes_size, already block aligned)][16B separator][raw middle][XOR tail]
    # HD (_h.dat) files carry a large unencrypted middle image segment after the
    # separator; regular files have gap == 16.  The AES segment is not PKCS7
    # padded in practice, so keep it verbatim (an accidental trailing 0x01 is
    # real image data; only fall back to stripping padding if the magic fails).
    plain = aes128_ecb_decrypt(data[15:15 + aes_size], aes_key)
    sep_len = 16 if gap >= 16 else 0
    raw_start = 15 + aes_size + sep_len
    raw_end = len(data) - xor_size
    middle = data[raw_start:raw_end] if raw_end > raw_start else b""
    start = len(data) - xor_size
    tail = bytes(b ^ (xor_key & 0xFF) for b in data[start:])
    payload = plain + middle + tail
    magic = detect_magic(payload)
    if magic is None:
        pad = plain[-1] if plain else 0
        if 1 <= pad <= 16 and plain.endswith(bytes([pad]) * pad):
            alt = plain[:-pad] + middle + tail
            magic = detect_magic(alt)
            if magic is not None:
                payload = alt
    if magic is None:
        raise MediaError("V2 payload is not a recognized image (wrong key or layout)")
    if magic == "wxgf":
        out, ext = wxgf_convert(payload)
        return out, magic, ext
    if magic == "jpg":
        end = payload.rfind(b"\xff\xd9")
        if end > 0:
            payload = payload[:end + 2]
    elif magic == "png":
        end = payload.find(b"IEND")
        if end > 0:
            payload = payload[:end + 8]
    elif magic == "webp" and len(payload) >= 8:
        riff_size = struct.unpack_from("<I", payload, 4)[0] + 8
        if 0 < riff_size <= len(payload):
            payload = payload[:riff_size]
    return payload, magic, magic


def _account_wxids(wechat_root: Path) -> list[str]:
    name = wechat_root.name
    out = []
    for cand in (re.sub(r"_[0-9a-fA-F]{4}$", "", name), name):
        if cand and cand not in out:
            out.append(cand)
    return out


def _kvcomm_candidates(wechat_root: Path) -> list[int]:
    docs = wechat_root.parent.parent
    app_data = docs / "app_data"
    dirs: list[Path] = []
    for pattern in ("net*/kvcomm", "ilink/kvcomm"):
        dirs.extend(sorted(app_data.glob(pattern)))
    seen: dict[int, float] = {}
    for d in dirs:
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            m = re.match(r"key_(\d+)_", e.name)
            if not m:
                continue
            uin = int(m.group(1))
            try:
                mt = e.stat().st_mtime
            except OSError:
                mt = 0
            seen[uin] = max(seen.get(uin, 0), mt)
    return [u for u, _ in sorted(seen.items(), key=lambda kv: kv[1], reverse=True)]


def _sample_v2_heads(wechat_root: Path, db_path: Path | None, n: int = 6) -> list[bytes]:
    paths: list[str] = []
    if db_path is not None and Path(db_path).is_file():
        try:
            uri = "file:%s?mode=ro" % db_path
            con = sqlite3.connect(uri, uri=True, timeout=10)
            try:
                rows = con.execute(
                    "SELECT abs_path FROM attachments WHERE kind='image' "
                    "AND decrypt_state IN ('v2_locked','v2') AND size>=64 "
                    "ORDER BY attachment_id DESC LIMIT ?", (n,)).fetchall()
                paths = [r[0] for r in rows]
            finally:
                con.close()
        except sqlite3.Error:
            paths = []
    if not paths:
        root = wechat_root / "msg" / "attach"
        try:
            for hash_dir in os.scandir(root):
                if not hash_dir.is_dir():
                    continue
                for month in os.scandir(hash_dir.path):
                    img_dir = os.path.join(month.path, "Img")
                    if not os.path.isdir(img_dir):
                        continue
                    for e in os.scandir(img_dir):
                        if e.name.endswith("_t.dat") and e.stat().st_size >= 64:
                            paths.append(e.path)
                            if len(paths) >= n:
                                break
                    if len(paths) >= n:
                        break
                if len(paths) >= n:
                    break
        except OSError:
            pass
    heads = []
    for p in paths:
        try:
            with open(p, "rb") as fh:
                h = fh.read(31)
            if len(h) == 31 and h[:6] == V2_MAGIC:
                heads.append(h)
        except OSError:
            continue
    return heads


class MediaDecoder:
    """Derives/caches the per-account V2 image key and decodes files to a cache."""

    _lock = threading.RLock()

    def __init__(self, cfg: Any, db_path: str | Path | None = None):
        self.cfg = cfg
        self.paths = cfg.paths
        self.work_dir = Path(self.paths.work_dir)
        self.db_path = Path(db_path) if db_path else self.paths.assets_db
        self._aes_key: bytes | None = None
        self._xor_key: int | None = None
        self.key_error: str | None = None
        self._key_lock = threading.Lock()

    # ---- keys ------------------------------------------------------------
    @property
    def key_cache_path(self) -> Path:
        return self.work_dir / "image_key.json"

    def _load_cached_key(self) -> tuple[bytes, int] | None:
        env_aes = os.environ.get("WCA_IMAGE_AES_KEY")
        if env_aes:
            try:
                xk = int(os.environ.get("WCA_IMAGE_XOR_KEY", "0"), 0)
            except ValueError:
                xk = 0
            return env_aes.encode()[:16], xk & 0xFF
        try:
            raw = json.loads(self.key_cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        item = (raw.get("accounts") or {}).get("default")
        if not item:
            return None
        try:
            return str(item["aes_key"]).encode()[:16], int(item["xor_key"]) & 0xFF
        except (KeyError, TypeError, ValueError):
            return None

    def _save_cached_key(self, aes_key: bytes, xor_key: int, uin: int | None) -> None:
        try:
            raw: dict[str, Any] = {"version": 1, "accounts": {}}
            if self.key_cache_path.is_file():
                try:
                    raw = json.loads(self.key_cache_path.read_text(encoding="utf-8"))
                except ValueError:
                    pass
            raw.setdefault("version", 1)
            raw.setdefault("accounts", {})
            raw["accounts"]["default"] = {
                "aes_key": aes_key.decode("ascii", "ignore"),
                "xor_key": int(xor_key),
                "uin": uin,
                "verified_at": int(time.time()),
            }
            self.work_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, tmp = tempfile.mkstemp(prefix=".image_key.", dir=str(self.work_dir))
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(raw, fh, ensure_ascii=False, indent=2)
                os.replace(tmp, self.key_cache_path)
                os.chmod(self.key_cache_path, 0o600)
            finally:
                try:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                except OSError:
                    pass
        except OSError:
            pass

    def _validate_key(self, key: bytes, heads: list[bytes]) -> bool:
        if not heads:
            return False
        try:
            for h in heads:
                first = aes128_ecb_decrypt(h[15:31], key)
                if detect_magic(first) is None:
                    return False
            return True
        except Exception:
            return False

    def ensure_key(self, force: bool = False) -> tuple[bytes, int]:
        with self._key_lock:
            if not force and self._aes_key is not None and self._xor_key is not None:
                return self._aes_key, self._xor_key
            heads = _sample_v2_heads(Path(self.paths.wechat_root), self.db_path)
            cached = None if force else self._load_cached_key()
            if cached and self._validate_key(cached[0], heads):
                self._aes_key, self._xor_key = cached
                self.key_error = None
                return cached
            if cached and not heads:
                # No sample to re-validate; trust the previously verified cache.
                self._aes_key, self._xor_key = cached
                self.key_error = None
                return cached
            wxs = _account_wxids(Path(self.paths.wechat_root))
            for uin in _kvcomm_candidates(Path(self.paths.wechat_root)):
                for wxid in wxs:
                    key = hashlib.md5((str(uin) + wxid).encode()).hexdigest()[:16].encode()
                    if self._validate_key(key, heads):
                        xk = uin & 0xFF
                        self._save_cached_key(key, xk, uin)
                        self._aes_key, self._xor_key = key, xk
                        self.key_error = None
                        return key, xk
            self.key_error = ("未找到可用的图片 V2 密钥（kvcomm 记录已轮换且没有通过校验的缓存）"
                              if heads else "没有 V2 样本可用于校验图片密钥")
            raise MediaKeyError(self.key_error)

    # ---- decode cache ----------------------------------------------------
    def decoded_rel(self, sha256: str, ext: str) -> str:
        return str(Path("decoded") / sha256[:2] / f"{sha256}.{ext}")

    def decoded_path_for(self, sha256: str, ext: str) -> Path:
        return self.work_dir / self.decoded_rel(sha256, ext)

    def decode_file(self, abs_path: str | Path, sha256: str) -> dict[str, Any]:
        """Decrypt a V2 .dat into the cache; returns metadata dict.

        {"rel_path": "decoded/ab/<sha>.jpg", "ext": "jpg", "format": "wxgf",
         "width": int|None, "height": int|None}
        """
        aes_key, xor_key = self.ensure_key()
        raw = Path(abs_path).read_bytes()
        payload, magic, ext = decrypt_v2_bytes(raw, aes_key, xor_key)
        rel = self.decoded_rel(sha256, ext)
        out = self.work_dir / rel
        out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not (out.is_file() and out.stat().st_size > 0):
            fd, tmp = tempfile.mkstemp(prefix=".dec-", dir=str(out.parent))
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(payload)
                os.replace(tmp, out)
                os.chmod(out, 0o600)
            finally:
                try:
                    if os.path.exists(tmp):
                        os.unlink(tmp)
                except OSError:
                    pass
        info: dict[str, Any] = {"rel_path": rel, "ext": ext, "format": magic,
                                "bytes": len(payload), "decoder_version": DECODER_VERSION}
        try:
            from PIL import Image
            with Image.open(out) as im:
                info["width"], info["height"] = im.size
        except Exception:
            pass
        return info


_MIME = {"jpg": "image/jpeg", "png": "image/png", "gif": "image/gif",
         "webp": "image/webp", "bmp": "image/bmp"}


def update_decoded_row(db_path: str | Path, attachment_id: int, info: dict[str, Any]) -> None:
    """Best-effort metadata update after an on-demand web decode."""
    try:
        con = sqlite3.connect(str(db_path), timeout=30)
    except sqlite3.Error:
        return
    try:
        con.execute("PRAGMA busy_timeout=30000")
        cols = {r[1] for r in con.execute("PRAGMA table_info(attachments)")}
        if "decoded_path" not in cols:
            return
        con.execute(
            "UPDATE attachments SET decoded_path=?, mime=?, meta_json=json_set("
            "coalesce(meta_json,'{}'),'$.decoded_format',?,'$.decoded_ext',?,"
            "'$.decoded_bytes',?,'$.decoder_version',?,'$.decoded_at',?) "
            "WHERE attachment_id=? AND decoded_path IS NULL",
            (info["rel_path"], _MIME.get(info.get("ext") or "", "image/jpeg"),
             info.get("format"), info.get("ext"), info.get("bytes"),
             info.get("decoder_version"), int(time.time()), int(attachment_id)))
        con.commit()
    except sqlite3.Error:
        pass
    finally:
        con.close()


def tesseract_command(cfg: Any) -> tuple[str | None, list[str]]:
    """Resolve the tesseract binary and extra args (tessdata dir)."""
    text_cfg = cfg.text
    exe = str(getattr(text_cfg, "tesseract", "") or "tesseract")
    resolved = shutil.which(exe) if "/" not in exe else (exe if os.path.exists(exe) else None)
    if not resolved:
        for cand in ("/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract", "/usr/bin/tesseract"):
            if os.path.exists(cand):
                resolved = cand
                break
    if not resolved:
        return None, []
    args: list[str] = []
    td = str(getattr(text_cfg, "tessdata_dir", "") or "").strip()
    langs = str(getattr(text_cfg, "ocr_langs", "chi_sim+eng") or "").split("+")
    candidate = td or str(Path(cfg.paths.work_dir) / "tessdata")
    if os.path.isdir(candidate):
        if all(os.path.exists(os.path.join(candidate, l.strip() + ".traineddata"))
               for l in langs if l.strip()):
            args += ["--tessdata-dir", candidate]
    return resolved, args


def vision_ocr_path(cfg: Any = None) -> str | None:
    """Bundled macOS Vision OCR helper (no Homebrew / external dylibs)."""
    env = os.environ.get("WCA_VISION_OCR")
    cands: list[Path] = []
    if env:
        cands.append(Path(env).expanduser())
    here = Path(__file__).resolve()
    # repo: engine/src/wca/wxmedia.py -> engine/bin; bundle: Resources/engine/src/wca -> Resources/bin
    cands += [
        here.parents[2] / "bin" / "wxidx-ocr",
        here.parents[3] / "bin" / "wxidx-ocr",
        here.parents[3] / "engine" / "bin" / "wxidx-ocr",
        Path("/Applications/Treemoir.app/Contents/Resources/bin/wxidx-ocr"),
    ]
    for p in cands:
        try:
            if p.is_file() and os.access(p, os.X_OK):
                return str(p)
        except OSError:
            continue
    return None


def ocr_command(cfg: Any) -> tuple[str | None, str | None, list[str]]:
    """Return (engine, executable, extra_args), preferring the bundled Vision helper.

    `WCA_OCR_ENGINE=tesseract` forces the legacy tesseract path; if the helper is
    missing the old tesseract lookup + tessdata fallback is used unchanged.
    """
    prefer = str(os.environ.get("WCA_OCR_ENGINE", "") or "").strip().lower()
    if prefer != "tesseract":
        vision = vision_ocr_path(cfg)
        if vision:
            return "vision", vision, []
    exe, args = tesseract_command(cfg)
    if exe:
        return "tesseract", exe, args
    return None, None, []
