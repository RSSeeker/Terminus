#!/usr/bin/env python3
"""Fetch one kernelcache out of a remote IPSW using HTTP range requests.

Usage: fetch_kernelcache.py <ipsw-url> <output-path> [--board <boardconfig>]

The stock Terminus build has to download the exact-build kernelcache on the
device, which depends on api.appledb.dev being reachable and on the CDN
honouring range requests. For the CI IPA we bundle the image instead, so the
app's bundledKernelcachePath lookup finds it and skips all network work.
"""
import argparse
import struct
import sys
import urllib.error
import urllib.request
import zlib

KERNELCACHE_PREFIX = "kernelcache.release."


class RangeReader:
    def __init__(self, url: str):
        self.url = url
        self.request_count = 0
        self._size = None

    def _open(self, method: str, start: int = None, end: int = None):
        req = urllib.request.Request(self.url, method=method)
        req.add_header("User-Agent", "fetch_kernelcache/1.0")
        if start is not None:
            req.add_header("Range", f"bytes={start}-{end}")
        return urllib.request.urlopen(req, timeout=120)

    def size(self) -> int:
        if self._size is not None:
            return self._size
        try:
            resp = self._open("HEAD")
            length = resp.headers.get("Content-Length")
            resp.close()
            if length and int(length) > 0:
                self._size = int(length)
                return self._size
        except urllib.error.HTTPError:
            pass
        # Fall back to a tiny range GET and read the total from Content-Range.
        resp = self._open("GET", 0, 0)
        content_range = resp.headers.get("Content-Range", "")
        resp.read()
        resp.close()
        if "/" in content_range:
            total = content_range.rsplit("/", 1)[1].strip()
            if total.isdigit():
                self._size = int(total)
                return self._size
        raise RuntimeError(f"cannot determine remote size for {self.url}")

    def read(self, start: int, end: int) -> bytes:
        if end < start:
            return b""
        self.request_count += 1
        try:
            resp = self._open("GET", start, end)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"range {start}-{end} failed: {exc}") from exc
        with resp:
            data = resp.read()
            if resp.status != 206:
                raise RuntimeError(
                    f"range {start}-{end}: expected HTTP 206, got {resp.status}")
        expected = end - start + 1
        if len(data) != expected:
            raise RuntimeError(
                f"range {start}-{end}: expected {expected} bytes, got {len(data)}")
        return data


def parse_eocd_tail(tail: bytes):
    pos = len(tail) - 22
    while pos >= 0 and tail[pos:pos + 4] != b"PK\x05\x06":
        pos -= 1
    if pos < 0:
        raise RuntimeError("not a ZIP: no end-of-central-directory record")
    _, _, _, _, entries, cd_size, cd_offset, _ = struct.unpack(
        "<IHHHHIIH", tail[pos:pos + 22])
    if entries == 0xFFFF or cd_offset == 0xFFFFFFFF or cd_size == 0xFFFFFFFF:
        locator_pos = pos - 20
        if locator_pos < 0:
            raise RuntimeError("ZIP64 EOCD locator not inside fetched tail")
        sig, _, eocd64_offset, _ = struct.unpack(
            "<IIQI", tail[locator_pos:pos])
        if sig != 0x07064B50:
            raise RuntimeError("ZIP64 EOCD locator missing")
        return None, eocd64_offset
    return (entries, cd_size, cd_offset), None


def read_central_directory(reader: RangeReader):
    size = reader.size()
    tail_len = min(size, 65557)
    tail = reader.read(size - tail_len, size - 1)
    basic, eocd64_offset = parse_eocd_tail(tail)
    if basic is None:
        raw = reader.read(eocd64_offset, eocd64_offset + 55)
        sig, _, _, _, _, _, _, _, cd_size, cd_offset = struct.unpack(
            "<4sQHHIIQQQQ", raw[:56])
        if sig != b"PK\x06\x06":
            raise RuntimeError("ZIP64 EOCD signature missing")
        basic = (None, cd_size, cd_offset)
    _, cd_size, cd_offset = basic
    cd = reader.read(cd_offset, cd_offset + cd_size - 1)
    entries = []
    pos = 0
    while pos + 46 <= len(cd) and cd[pos:pos + 4] == b"PK\x01\x02":
        (_, _, _, flags, method, _, _, crc, csize, usize, nlen, elen, clen,
         _, _, _, lho) = struct.unpack("<4sHHHHHHIIIHHHHHII", cd[pos:pos + 46])
        name = cd[pos + 46:pos + 46 + nlen].decode("utf-8", "replace")
        extra = cd[pos + 46 + nlen:pos + 46 + nlen + elen]
        pos += 46 + nlen + elen + clen
        if csize == 0xFFFFFFFF or usize == 0xFFFFFFFF or lho == 0xFFFFFFFF:
            q = 0
            while q + 4 <= len(extra):
                hid, hlen = struct.unpack("<HH", extra[q:q + 4])
                if hid == 0x0001:
                    fields = extra[q + 4:q + 4 + hlen]
                    fpos = 0
                    if usize == 0xFFFFFFFF:
                        usize = struct.unpack("<Q", fields[fpos:fpos + 8])[0]
                        fpos += 8
                    if csize == 0xFFFFFFFF:
                        csize = struct.unpack("<Q", fields[fpos:fpos + 8])[0]
                        fpos += 8
                    if lho == 0xFFFFFFFF:
                        lho = struct.unpack("<Q", fields[fpos:fpos + 8])[0]
                    break
                q += 4 + hlen
        entries.append({
            "name": name, "flags": flags, "method": method,
            "crc": crc, "csize": csize, "usize": usize, "lho": lho,
        })
    return entries


def pick_kernelcache(entries, board: str):
    kernelcaches = [e for e in entries
                    if e["name"].startswith(KERNELCACHE_PREFIX)
                    and "/" not in e["name"]]
    if not kernelcaches:
        raise RuntimeError("archive has no root kernelcache.release.* entry")
    names = [e["name"] for e in kernelcaches]
    if not board:
        if len(kernelcaches) == 1:
            return kernelcaches[0]
        raise RuntimeError(f"multiple kernelcaches, pass --board: {names}")
    board = board.lower()
    candidates = [board]
    if board.endswith("ap"):
        candidates.append(board[:-2])
    for candidate in candidates:
        wanted = KERNELCACHE_PREFIX + candidate
        for entry in kernelcaches:
            if entry["name"] == wanted:
                return entry
    raise RuntimeError(
        f"no kernelcache matches board {board}; archive has {names}")


def read_entry(reader: RangeReader, entry):
    if entry["method"] not in (0, 8):
        raise RuntimeError(f"unsupported compression method {entry['method']}")
    local = reader.read(entry["lho"], entry["lho"] + 29)
    if local[0:4] != b"PK\x03\x04":
        raise RuntimeError("bad local file header signature")
    nlen, elen = struct.unpack("<HH", local[26:30])
    data_start = entry["lho"] + 30 + nlen + elen
    raw = reader.read(data_start, data_start + entry["csize"] - 1)
    if entry["method"] == 0:
        data = raw
    else:
        data = zlib.decompress(raw, -zlib.MAX_WBITS)
    if len(data) != entry["usize"]:
        raise RuntimeError(
            f"{entry['name']}: size mismatch {len(data)} != {entry['usize']}")
    if (zlib.crc32(data) & 0xFFFFFFFF) != entry["crc"]:
        raise RuntimeError(f"{entry['name']}: CRC mismatch")
    return data


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("ipsw_url")
    parser.add_argument("output_path")
    parser.add_argument("--board", default="")
    args = parser.parse_args()

    reader = RangeReader(args.ipsw_url)
    print(f"remote zip: {args.ipsw_url} ({reader.size()} bytes)")
    entries = read_central_directory(reader)
    entry = pick_kernelcache(entries, args.board)
    print(f"entry: {entry['name']} compressed={entry['csize']} "
          f"uncompressed={entry['usize']}")
    data = read_entry(reader, entry)
    with open(args.output_path, "wb") as handle:
        handle.write(data)
    print(f"wrote {len(data)} bytes to {args.output_path} "
          f"({reader.request_count} range requests)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
