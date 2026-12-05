"""Losslessly optimize existing DEFLATE streams in an unsigned ZIP archive.

Retain local/central headers, extra fields, attributes, comments, entry order,
compression methods and data descriptors. Only compressed lengths and offsets
may change, except for verified PNG IDAT optimization in APK resources.
Android alignment and signing must run after this operation.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import hashlib
import importlib.metadata
import os
import re
import subprocess
from pathlib import Path
import struct
import tempfile
import zipfile
import zlib

import zopfli.zlib

from optimize_png import optimize_png, verify_tool

VERSION = "0.2.3.post1"
ITERATIONS = 15
EOCD = struct.Struct("<4s4H2IH")
CENTRAL = struct.Struct("<4s6H3I5H2I")
LOCAL = struct.Struct("<4s5H3I2H")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def deflate(data):
    return zopfli.zlib.compress(data, numiterations=ITERATIONS)[2:-4]


def optimize_stream(task):
    path, offset, compressed_size, size, crc, method, png = task
    with open(path, "rb") as stream:
        stream.seek(offset)
        raw = stream.read(compressed_size)
    data = zlib.decompress(raw, -15) if method == zipfile.ZIP_DEFLATED else raw
    require(len(data) == size and zlib.crc32(data) == crc, "Invalid ZIP stream")
    candidate = deflate(data) if method == zipfile.ZIP_DEFLATED else raw
    if len(candidate) >= len(raw):
        candidate = raw
    changed_png = False
    if png:
        optimized = optimize_png(data)
        if optimized != data:
            packed = deflate(optimized) if method == zipfile.ZIP_DEFLATED else optimized
            if len(packed) < len(candidate):
                candidate, data, changed_png = packed, optimized, True
    if candidate == raw:
        return None
    require((zlib.decompress(candidate, -15) if method == zipfile.ZIP_DEFLATED else candidate) == data,
            "Optimized ZIP content mismatch")
    return candidate, len(data), zlib.crc32(data), hashlib.sha256(data).digest() if changed_png else None


def inventory(path):
    with zipfile.ZipFile(path) as archive:
        entries = []
        names = set()
        for entry in archive.infolist():
            require(entry.filename not in names, "Duplicate ZIP entry: " + entry.filename)
            names.add(entry.filename)
            digest = hashlib.sha256()
            with archive.open(entry) as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            entries.append((entry.filename, entry.compress_type, entry.flag_bits,
                            entry.date_time, entry.create_system, entry.create_version,
                            entry.extract_version, entry.internal_attr, entry.external_attr,
                            entry.extra, entry.comment, entry.CRC, entry.file_size,
                            digest.digest()))
        return archive.comment, entries


def parse(data):
    # No ZIP64/multi-disk/encrypted archives are needed for current APK/module
    # outputs. Fail closed rather than silently rewriting unsupported metadata.
    end = data.rfind(b"PK\x05\x06", max(0, len(data)-65557))
    while end >= 0:
        if end+EOCD.size <= len(data):
            record = EOCD.unpack_from(data, end)
            if end+EOCD.size+record[-1] == len(data):
                break
        end = data.rfind(b"PK\x05\x06", max(0, len(data)-65557), end)
    require(end >= 0, "Missing ZIP end record")
    _, disk, central_disk, disk_count, count, central_size, central_offset, _ = record
    require(disk == central_disk == 0 and disk_count == count and count < 65535,
            "Unsupported multi-disk or ZIP64 archive")
    require(central_offset+central_size == end, "Unexpected ZIP central directory layout")
    require(data[max(0, central_offset-16):central_offset] != b"APK Sig Block 42",
            "Refusing to optimize a signed APK")
    entries = []
    cursor = central_offset
    for _ in range(count):
        fields = CENTRAL.unpack_from(data, cursor)
        require(fields[0] == b"PK\x01\x02", "Invalid central header")
        flags, method, crc, compressed_size, size = fields[3], fields[4], fields[7], fields[8], fields[9]
        name_len, extra_len, comment_len, disk_start = fields[10:14]
        offset = fields[-1]
        require(disk_start == 0 and not flags & (1 | 64 | 8192),
                "Unsupported encrypted or multi-disk entry")
        require(method in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED), "Unsupported ZIP compression method")
        require(max(compressed_size, size, offset) < 0xffffffff, "Unsupported ZIP64 entry")
        central_end = cursor + CENTRAL.size + name_len + extra_len + comment_len
        require(central_end <= end and offset+LOCAL.size <= central_offset, "Invalid ZIP entry bounds")
        local = LOCAL.unpack_from(data, offset)
        require(local[0] == b"PK\x03\x04" and local[2:4] == (flags, method),
                "Local/central ZIP header mismatch")
        require(local[7:9] == (compressed_size, size) or
                (flags & 8 and local[7] in (0, compressed_size) and local[8] in (0, size)),
                "Invalid local size or unsupported ZIP64 local header")
        name = data[cursor+CENTRAL.size:cursor+CENTRAL.size+name_len]
        require(data[offset+LOCAL.size:offset+LOCAL.size+local[-2]] == name,
                "Local/central ZIP name mismatch")
        payload = offset + LOCAL.size + local[-2] + local[-1]
        finish = payload + compressed_size
        descriptor = None
        if flags & 8:
            # Signature is optional. Try both encodings because CRC may equal
            # the signature value itself.
            for start in (finish+4, finish):
                if start != finish and data[finish:start] != b"PK\x07\x08":
                    continue
                if start+12 <= central_offset and struct.unpack_from("<III", data, start) == (crc, compressed_size, size):
                    descriptor = start
                    break
            require(descriptor is not None, "Invalid or ZIP64 data descriptor")
            finish = descriptor+12
        require(finish <= central_offset, "ZIP entry overlaps central directory")
        entries.append((cursor, central_end, offset, payload, finish, descriptor,
                        method, compressed_size, size, crc))
        cursor = central_end
    require(cursor == end, "Unexpected central directory entries")
    ordered = sorted(entries, key=lambda entry: entry[2])
    require(all(a[4] <= b[2] for a, b in zip(ordered, ordered[1:])), "Overlapping ZIP entries")
    return entries, ordered, central_offset, end


def drawable_png_paths(source, aapt2):
    """Resolve file paths through resources.arsc, not obfuscated ZIP names."""
    dump = subprocess.check_output([aapt2, "dump", "resources", str(source)], encoding="utf-8")
    drawables, other = set(), set()
    drawable = False
    for line in dump.splitlines():
        resource = re.match(r"\s*resource 0x[0-9a-fA-F]+ (\S+)/", line)
        if resource:
            drawable = resource[1].split(".")[0] in ("drawable", "mipmap")
        elif re.match(r"\s*(Package|type)\s", line):
            drawable = False
        match = re.search(r"\(file\) (res/\S+\.png)(?:\s+type=(\S+))?", line, re.I)
        if match:
            (drawables if drawable and match[2] == "PNG" else other).add(match[1])
    return drawables - other


def optimize(source: Path, target: Path, workers: int, aapt2: str | None = None):
    source, target = source.resolve(), target.resolve()
    require(source != target, "Source and target must differ")
    require(importlib.metadata.version("zopfli") == VERSION, "Unexpected Zopfli version")
    if aapt2:
        verify_tool()
    png_paths = drawable_png_paths(source, aapt2) if aapt2 else set()
    before = inventory(source)
    data = source.read_bytes()
    entries, ordered, central_offset, end = parse(data)
    # Only compiled drawable resources are eligible. Raw resources and assets
    # may be consumed as byte streams by application code.
    indices = {e[0]: i for i, e in enumerate(entries)}
    def png_entry(e):
        name = before[1][indices[e[0]]][0]
        return name in png_paths
    eligible = {e[0] for e in ordered if e[8] > 0 and (e[6] == zipfile.ZIP_DEFLATED or png_entry(e))}
    tasks = [(str(source), e[3], e[7], e[8], e[9], e[6], png_entry(e))
             for e in ordered if e[0] in eligible]
    print(f"Zopfli {VERSION}: optimizing {len(tasks):,} entries ({ITERATIONS} iterations, {workers} workers)", flush=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".zopfli-", dir=target.parent)
    temp = Path(tmp)
    try:
        # Bounded parallelism avoids buffering every uncompressed entry.
        # Process workers work on the original archive, not shared output.
        with os.fdopen(fd, "wb") as out, ProcessPoolExecutor(max_workers=workers) as pool:
            results = iter(pool.map(optimize_stream, tasks, chunksize=1, buffersize=workers*2))
            offsets = {}
            pos = changed = processed = changed_png = 0
            for entry in ordered:
                c, _, offset, payload, finish, descriptor, method, compressed_size, size, _ = entry
                out.write(data[pos:offset])
                offsets[c] = (out.tell(), compressed_size, size, entry[-1])
                candidate = None
                if c in eligible:
                    candidate = next(results)
                    processed += 1
                    if processed % 500 == 0:
                        print(f"Zopfli: {processed:,}/{len(tasks):,} entries processed", flush=True)
                if candidate is None:
                    out.write(data[offset:finish])
                else:
                    candidate, new_size, crc, png_digest = candidate
                    header = bytearray(data[offset:payload])
                    # Data descriptor entries can leave these header fields zero.
                    if not header[6] & 8 or struct.unpack_from("<I", header, 14)[0]:
                        struct.pack_into("<I", header, 14, crc)
                    if not header[6] & 8 or struct.unpack_from("<I", header, 18)[0]:
                        struct.pack_into("<I", header, 18, len(candidate))
                    if not header[6] & 8 or struct.unpack_from("<I", header, 22)[0]:
                        struct.pack_into("<I", header, 22, new_size)
                    out.write(header)
                    out.write(candidate)
                    tail = bytearray(data[payload+compressed_size:finish])
                    if descriptor is not None:
                        struct.pack_into("<III", tail, descriptor-(payload+compressed_size), crc, len(candidate), new_size)
                    out.write(tail)
                    offsets[c] = (offsets[c][0], len(candidate), new_size, crc)
                    if png_digest is not None:
                        index = indices[c]
                        before[1][index] = (*before[1][index][:-3], crc, new_size, png_digest)
                        changed_png += 1
                    changed += 1
                pos = finish
            out.write(data[pos:central_offset])
            new_central = out.tell()
            for entry in entries:
                c, central_end = entry[:2]
                header = bytearray(data[c:central_end])
                offset, compressed_size, size, crc = offsets[c]
                struct.pack_into("<III", header, 16, crc, compressed_size, size)
                struct.pack_into("<I", header, 42, offset)
                out.write(header)
            trailer = bytearray(data[end:])
            struct.pack_into("<II", trailer, 12, out.tell()-new_central, new_central)
            out.write(trailer)
        require(inventory(temp) == before, "ZIP contents or metadata changed")
        require(temp.stat().st_size <= source.stat().st_size, "Optimized archive grew")
        os.replace(temp, target)
        print(f"Zopfli: {changed}/{len(tasks)} entries improved ({changed_png} PNGs); "
              f"{source.stat().st_size-target.stat().st_size:,} bytes saved", flush=True)
    finally:
        temp.unlink(missing_ok=True)


def extraction_manifest(data):
    """Change the explicit Android application boolean, not arbitrary strings.

    Unsupported or missing attributes leave the APK unchanged. The resource
    map and namespace must agree with android:extractNativeLibs.
    """
    require(len(data) >= 8 and struct.unpack_from("<HHI", data) == (3, 8, len(data)), "Invalid binary manifest")
    strings = []
    resource_ids = []
    stack = []
    matches = []
    offset = 8
    while offset < len(data):
        kind, header, length = struct.unpack_from("<HHI", data, offset)
        require(8 <= header <= length and offset + length <= len(data), "Invalid manifest chunk")
        end = offset + length
        if kind == 1:
            require(not strings and header >= 28, "Invalid manifest string pool")
            count, styles, flags, start, style_start = struct.unpack_from("<5I", data, offset + 8)
            require(header + 4 * (count + styles) <= start <= length, "Invalid string pool bounds")
            limit = offset + (style_start or length)
            require(offset + start <= limit <= end, "Invalid string pool extent")
            def read_length(pos, utf8):
                width = 1 if utf8 else 2
                require(pos + width <= limit, "Truncated string length")
                value = int.from_bytes(data[pos:pos+width], "little")
                pos += width
                bit = 0x80 if utf8 else 0x8000
                if value & bit:
                    require(pos + width <= limit, "Truncated string length")
                    value = ((value & (bit - 1)) << (8 * width)) | int.from_bytes(data[pos:pos+width], "little")
                    pos += width
                return value, pos
            for index in range(count):
                pos = offset + start + struct.unpack_from("<I", data, offset + header + index * 4)[0]
                utf8 = bool(flags & 256)
                size, pos = read_length(pos, utf8)
                if utf8:
                    size, pos = read_length(pos, True)
                else:
                    size *= 2
                width = 1 if utf8 else 2
                require(pos + size + width <= limit and data[pos+size:pos+size+width] == bytes(width), "Invalid string extent")
                strings.append(data[pos:pos+size].decode("utf-8" if utf8 else "utf-16-le"))
        elif kind == 0x180:
            require(header == 8 and (length - header) % 4 == 0 and not resource_ids, "Invalid manifest resource map")
            resource_ids = list(struct.unpack_from(f"<{(length-header)//4}I", data, offset + header))
        elif kind == 0x102:
            require(header == 16 and length >= 36, "Invalid manifest element")
            ns, name, start, size, count = struct.unpack_from("<IIHHH", data, offset + 16)
            require(name < len(strings) and start >= 20 and size == 20 and 16 + start + size * count <= length, "Invalid manifest attributes")
            tag = strings[name]
            if stack == ["manifest"] and tag == "application":
                for index in range(count):
                    pos = offset + 16 + start + size * index
                    ans, an, raw, value_size, zero, typ, value = struct.unpack_from("<IIIHBBI", data, pos)
                    require(an < len(strings), "Invalid manifest attribute name")
                    if strings[an] != "extractNativeLibs":
                        continue
                    if not (ans < len(strings) and strings[ans] == "http://schemas.android.com/apk/res/android"):
                        continue
                    if not (an < len(resource_ids) and resource_ids[an] == 0x010104ea and raw == 0xffffffff and value_size == 8 and zero == 0 and typ == 0x12):
                        return None
                    matches.append((pos + 16, value))
            stack.append(tag)
        elif kind == 0x103:
            require(header == 16 and length >= 24 and bool(stack), "Invalid manifest end element")
            name = struct.unpack_from("<I", data, offset + 20)[0]
            require(name < len(strings) and stack.pop() == strings[name], "Unbalanced manifest elements")
        offset = end
    require(not stack, "Unbalanced manifest")
    if len(matches) != 1:
        return None
    pos, value = matches[0]
    if value != 0:
        return data
    changed = bytearray(data)
    struct.pack_into("<I", changed, pos, 0xffffffff)
    return bytes(changed)


def native_deflate(source: Path, target: Path):
    """Convert stored native libraries only, retaining all other raw streams.

    This changes installation behavior and is deliberately separate from the
    lossless optimizer. Only pre-sign packaging inputs
    without an APK signing block may enter.
    """
    source, target = source.resolve(), target.resolve()
    require(source != target, "Source and target must differ")
    data = source.read_bytes()
    entries, ordered, central_offset, end = parse(data)
    before = inventory(source)
    by_index = {entry[0]: i for i, entry in enumerate(entries)}
    names = [row[0] for row in before[1]]
    # parse() rejects APK signing blocks. The pre-sign packaging input can
    # retain stale JAR signature entries from the patcher after notice insertion;
    # preserve them verbatim, just like the ordinary optimizer. Final apksigner
    # replaces them using the existing package identity.
    native = {e[0] for e in ordered if e[6] == zipfile.ZIP_STORED and re.fullmatch(r"lib/(?:arm64-v8a|armeabi-v7a|armeabi|x86|x86_64|mips|mips64|riscv64)/[^/]+\.so", names[by_index[e[0]]])}
    manifest = next((e for e in entries if names[by_index[e[0]]] == "AndroidManifest.xml"), None)
    require(manifest is not None, "APK has no AndroidManifest.xml")
    changed = {}
    if native:
        with zipfile.ZipFile(source) as archive:
            original = archive.read("AndroidManifest.xml")
            replacement = extraction_manifest(original)
            if replacement is not None:
                for entry in ordered:
                    if entry[0] not in native:
                        continue
                    raw = data[entry[3]:entry[3]+entry[7]]
                    require(raw.startswith(b"\x7fELF"), "Native entry is not ELF")
                    packed = zlib.compress(raw, 9, wbits=-15)
                    if len(packed) < len(raw):
                        changed[entry[0]] = (packed, 8, len(raw), entry[-1], None)
                if changed and replacement != original:
                    method = manifest[6]
                    packed = zlib.compress(replacement, 9, wbits=-15) if method == 8 else replacement
                    changed[manifest[0]] = (packed, method, len(replacement), zlib.crc32(replacement), hashlib.sha256(replacement).digest())
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".native-", dir=target.parent)
    temp = Path(tmp)
    try:
        with os.fdopen(fd, "wb") as out:
            offsets = {}
            pos = 0
            for e in ordered:
                c, _, offset, payload, finish, descriptor, method, packed_size, size, crc = e
                out.write(data[pos:offset])
                new_offset = out.tell()
                if c not in changed:
                    out.write(data[offset:finish])
                else:
                    packed, method, size, crc, digest = changed[c]
                    header = bytearray(data[offset:payload])
                    struct.pack_into("<H", header, 8, method)
                    for field, value in ((14, crc), (18, len(packed)), (22, size)):
                        if not header[6] & 8 or struct.unpack_from("<I", header, field)[0]:
                            struct.pack_into("<I", header, field, value)
                    out.write(header)
                    out.write(packed)
                    tail = bytearray(data[payload+packed_size:finish])
                    if descriptor is not None:
                        struct.pack_into("<III", tail, descriptor-(payload+packed_size), crc, len(packed), size)
                    out.write(tail)
                    packed_size = len(packed)
                    index = by_index[c]
                    expected = list(before[1][index])
                    expected[1] = method
                    expected[-3:-1] = [crc, size]
                    if digest is not None:
                        expected[-1] = digest
                    before[1][index] = tuple(expected)
                offsets[c] = (new_offset, method, packed_size, size, crc)
                pos = finish
            out.write(data[pos:central_offset])
            new_central = out.tell()
            for e in entries:
                c, central_end = e[:2]
                header = bytearray(data[c:central_end])
                offset, method, packed_size, size, crc = offsets[c]
                struct.pack_into("<H", header, 10, method)
                struct.pack_into("<III", header, 16, crc, packed_size, size)
                struct.pack_into("<I", header, 42, offset)
                out.write(header)
            trailer = bytearray(data[end:])
            struct.pack_into("<II", trailer, 12, out.tell()-new_central, new_central)
            out.write(trailer)
        require(inventory(temp) == before, "Native compression changed unexpected ZIP contents or metadata")
        require(temp.stat().st_size <= source.stat().st_size, "Native compression grew archive")
        os.replace(temp, target)
        print(f"Native compression: {len(set(changed) & native)} libraries converted; {source.stat().st_size-target.stat().st_size:,} bytes saved", flush=True)
    finally:
        temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--native-only", action="store_true", help="Convert stored ELF libraries with extraction enabled")
    parser.add_argument("--workers", type=int, default=min(4, os.cpu_count() or 1))
    parser.add_argument("--aapt2", help="Optimize PNG files referenced by drawable/mipmap resources using this aapt2")
    args = parser.parse_args()
    require(1 <= args.workers <= 16, "Invalid worker count")
    if args.native_only:
        native_deflate(args.source, args.target)
    else:
        optimize(args.source, args.target, args.workers, args.aapt2)


if __name__ == "__main__":
    main()
