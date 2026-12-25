# -*- coding: utf-8 -*-
"""对构建好的 exe 就地打「本地适配器地址」补丁。

用法：python patch_exe.py <exe路径>
先备份 <exe>.orig，再把 4 个地址常量替换成本地 127.0.0.1:8765。
"""
from __future__ import annotations

import marshal
import shutil
import struct
import sys
import zlib
from pathlib import Path

PORT = 8765
REPLACEMENTS = [
    (b"https://openrouter.ai/api/alpha/decisions", f"http://127.0.0.1:{PORT}/api/alpha/decisions".encode()),
    (b"https://openrouter.ai/api/v1/auth/key", f"http://127.0.0.1:{PORT}/api/v1/auth/key".encode()),
    (b"https://openrouter.ai/api/v1", f"http://127.0.0.1:{PORT}/api/v1".encode()),
    (b"https://api.deepseek.com", f"http://127.0.0.1:{PORT}///".encode()),
]

COOKIE_FORMAT = "!8sIIII64s"
COOKIE_LEN = struct.calcsize(COOKIE_FORMAT)
COOKIE_MAGIC = b"MEI\014\013\012\013\016"
TOC_ENTRY_FORMAT = "!IIIIBc"
TOC_ENTRY_LEN = struct.calcsize(TOC_ENTRY_FORMAT)


def read_archive(data: bytes):
    magic, archive_len, toc_off, toc_len, pyvers, pylib = struct.unpack(COOKIE_FORMAT, data[-COOKIE_LEN:])
    if magic != COOKIE_MAGIC:
        raise SystemExit("不是 PyInstaller 存档")
    start = len(data) - archive_len
    toc = data[start + toc_off: start + toc_off + toc_len]
    entries, pos = [], 0
    while pos < len(toc):
        el, off, dl, ul, cf, tc = struct.unpack(TOC_ENTRY_FORMAT, toc[pos:pos + TOC_ENTRY_LEN])
        nlen = el - TOC_ENTRY_LEN
        name = toc[pos + TOC_ENTRY_LEN: pos + TOC_ENTRY_LEN + nlen].rstrip(b"\0").decode("utf-8")
        pos += el
        blob = data[start + off: start + off + dl]
        if cf:
            blob = zlib.decompress(blob)
        entries.append((name, blob, bool(cf), tc.decode("ascii")))
    return data[:start], entries, pylib.rstrip(b"\0"), pyvers


def serialize_toc(toc) -> bytes:
    chunks = []
    for offset, stored_len, data_len, compress, typecode, name in toc:
        nb = name.encode("utf-8")
        name_length = len(nb) + 1
        entry_length = TOC_ENTRY_LEN + name_length
        if entry_length % 16:
            name_length += 16 - (entry_length % 16)
        chunks.append(struct.pack(TOC_ENTRY_FORMAT + f"{name_length}s",
                                  TOC_ENTRY_LEN + name_length, offset, stored_len, data_len,
                                  compress, typecode.encode("ascii"), nb))
    return b"".join(chunks)


def build_archive(entries, pylib: bytes, pyvers: int) -> bytes:
    out, toc = bytearray(), []
    for name, data, compress, typecode in entries:
        offset = len(out)
        stored = zlib.compress(data, 9) if compress else data
        out += stored
        toc.append((offset, len(stored), len(data), int(bool(compress)), typecode, name))
    toc_offset = len(out)
    toc_data = serialize_toc(toc)
    out += toc_data
    archive_length = len(out) + COOKIE_LEN
    out += struct.pack(COOKIE_FORMAT, COOKIE_MAGIC, archive_length, toc_offset,
                       len(toc_data), pyvers, pylib[:64])
    return bytes(out)


def patch_pyz(pyz: bytes):
    pyc_magic = pyz[4:8]
    toc_off = struct.unpack("!i", pyz[8:12])[0]
    toc = marshal.loads(pyz[toc_off:])
    out = bytearray(b"PYZ\x00" + pyc_magic + b"\x00\x00\x00\x00")
    new_toc, total = [], 0
    for name, (typ, pos, length) in toc:
        blob = pyz[pos:pos + length]
        try:
            raw = zlib.decompress(blob)
        except zlib.error:
            raw = None
        if raw is not None:
            changed = False
            for old, new in REPLACEMENTS:
                n = raw.count(old)
                if n:
                    raw = raw.replace(old, new)
                    total += n
                    changed = True
            if changed:
                blob = zlib.compress(raw, 9)
        off = len(out)
        out += blob
        new_toc.append((name, (typ, off, len(blob))))
    toc_pos = len(out)
    out += marshal.dumps(new_toc)
    out[8:12] = struct.pack("!i", toc_pos)
    return bytes(out), total


def main(path: str) -> int:
    exe = Path(path)
    data = exe.read_bytes()
    boot, entries, pylib, pyvers = read_archive(data)
    patched, total = [], 0
    for name, blob, compress, typecode in entries:
        if name == "PYZ.pyz":
            blob, n = patch_pyz(blob)
            total += n
        patched.append((name, blob, compress, typecode))
    if total == 0:
        print("没有匹配到任何地址，可能版本变了")
        return 2
    backup = exe.with_suffix(exe.suffix + ".orig")
    if not backup.exists():
        shutil.copy2(exe, backup)
    exe.write_bytes(boot + build_archive(patched, pylib, pyvers))
    print(f"已替换 {total} 处地址 -> {exe}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
