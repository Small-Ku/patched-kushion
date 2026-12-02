"""Optimize PNG IDAT without changing pixel samples or non-IDAT chunks.

Only static PNGs with understood chunk semantics are eligible. Keep the
original chunks verbatim, including Android NinePatch and color metadata.
"""
from __future__ import annotations

import io
import struct
import subprocess
import zlib

from PIL import Image

VERSION = "10.2.1"
SIGNATURE = b"\x89PNG\r\n\x1a\n"
# Unknown ancillary chunks can carry image offsets or integrity information.
SAFE_CHUNKS = {
    b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"cHRM", b"gAMA",
    b"iCCP", b"sBIT", b"sRGB", b"cICP", b"mDCV", b"cLLI", b"bKGD",
    b"hIST", b"pHYs", b"sPLT", b"tIME", b"iTXt", b"tEXt", b"zTXt",
    b"eXIf", b"npTc", b"npLb", b"npOl",
}


def chunks(data):
    if not data.startswith(SIGNATURE):
        raise ValueError("Not a PNG")
    result = []
    offset = len(SIGNATURE)
    while offset+12 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, offset)
        end = offset+12+size
        if end > len(data):
            raise ValueError("Truncated PNG chunk")
        payload = data[offset+8:end-4]
        if zlib.crc32(kind+payload) != struct.unpack_from(">I", data, end-4)[0]:
            raise ValueError("Invalid PNG CRC")
        result.append((kind, payload, data[offset:end]))
        offset = end
        if kind == b"IEND":
            break
    if offset != len(data) or not result or result[0][0] != b"IHDR" or result[-1][0] != b"IEND":
        raise ValueError("Invalid PNG chunk layout")
    return result


def metadata(records):
    return [raw for kind, _, raw in records if kind != b"IDAT"]


def pixels(data):
    with Image.open(io.BytesIO(data)) as im:
        im.load()
        return im.mode, im.size, im.tobytes()


def optimize_png(data):
    try:
        original = chunks(data)
        if any(kind not in SAFE_CHUNKS for kind, _, _ in original):
            return data
        width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", original[0][1])
        # Pillow can truncate 16-bit RGB/RGBA samples; do not use it to prove
        # equivalence of those formats. Also bound memory for hostile inputs.
        if depth > 8 or width*height > 16_777_216 or interlace:
            return data
        ids = [i for i, (kind, _, _) in enumerate(original) if kind == b"IDAT"]
        if not ids or ids != list(range(ids[0], ids[-1]+1)):
            return data
    except (ValueError, struct.error):
        return data
    result = subprocess.run(
        ["oxipng", "-o", "max", "--fast", "--nx", "--interlace", "keep",
         "--zopfli", "--zi", "15", "--threads", "1", "--quiet", "--stdout", "-"],
        input=data, capture_output=True, check=True,
    )
    if not result.stdout:
        return data
    optimized = chunks(result.stdout)
    if optimized[0][1] != original[0][1]:
        raise ValueError("Oxipng changed IHDR")
    # Keep the original chunk bytes/order rather than relying on Oxipng's
    # metadata handling (including private Android chunks).
    idat = b"".join(raw for kind, _, raw in optimized if kind == b"IDAT")
    if not idat:
        raise ValueError("Oxipng produced no IDAT")
    candidate = SIGNATURE + b"".join(raw for _, _, raw in original[:ids[0]]) + idat + b"".join(
        raw for _, _, raw in original[ids[-1]+1:])
    if len(candidate) >= len(data):
        return data
    if metadata(chunks(candidate)) != metadata(original) or pixels(candidate) != pixels(data):
        raise ValueError("PNG optimization changed metadata or samples")
    return candidate


def verify_tool():
    version = subprocess.check_output(["oxipng", "--version"], text=True).strip()
    if version != f"oxipng {VERSION}":
        raise ValueError(f"Unexpected Oxipng version: {version}")
