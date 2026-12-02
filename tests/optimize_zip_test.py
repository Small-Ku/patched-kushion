"""Regression tests for raw ZIP optimization and archive metadata."""
import io
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from optimize_zip import inventory, parse


class NonSeekable(io.BytesIO):
    def seek(self, *args):
        raise OSError("nonseekable")


def run(src, dest, success=True):
    result = subprocess.run([sys.executable, str(ROOT/"scripts/optimize_zip.py"),
                             str(src), str(dest), "--workers", "2"], capture_output=True, text=True)
    assert (result.returncode == 0) == success, result.stdout + result.stderr
    if not success:
        assert not dest.exists()
    return result.stdout


def create(file):
    with zipfile.ZipFile(file, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        z.comment = b"archive comment"
        info = zipfile.ZipInfo("module/customize.sh", (2026, 1, 2, 3, 4, 6))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o100755 << 16
        info.comment = b"entry comment"
        info.extra = struct.pack("<HH4s", 0xCAFE, 4, b"test")
        z.writestr(info, b"echo hello world\n"*2000, compresslevel=1)
        z.writestr("lib/arm64-v8a/libtest.so", b"native"*1000, compress_type=zipfile.ZIP_STORED)
        z.writestr("empty", b"")
        z.writestr("unicode/\u6afb\u82b1.txt", b"text"*1000)
        z.writestr("module/", b"", compress_type=zipfile.ZIP_STORED)


with tempfile.TemporaryDirectory() as d:
    root = Path(d)
    for descriptor in (False, True):
        src = root/f"input-{descriptor}.zip"
        dest = root/f"output-{descriptor}.zip"
        if descriptor:
            buf = NonSeekable()
            create(buf)
            src.write_bytes(buf.getvalue())
        else:
            create(src)
        before = inventory(src)
        assert "bytes saved" in run(src, dest)
        assert inventory(dest) == before
        assert dest.stat().st_size < src.stat().st_size
        data = src.read_bytes()
        after = dest.read_bytes()
        original = [e for e in parse(data)[0] if e[6] == zipfile.ZIP_STORED]
        updated = [e for e in parse(after)[0] if e[6] == zipfile.ZIP_STORED]
        assert len(original) == len(updated)
        for a, b in zip(original, updated):
            assert data[a[2]:a[4]] == after[b[2]:b[4]]
        repeat = root/f"repeat-{descriptor}.zip"
        run(dest, repeat)
        assert repeat.read_bytes() == after

    # Signed APK signing block rejection (synthetic marker, never real keys).
    src = root/"input-False.zip"
    data = src.read_bytes()
    _, _, start, end = parse(data)
    mark = b"APK Sig Block 42"
    signed = bytearray(data[:start]+mark+data[start:])
    struct.pack_into("<I", signed, end+len(mark)+16, start+len(mark))
    (root/"signed.apk").write_bytes(signed)
    run(root/"signed.apk", root/"signed-output.apk", False)

    with zipfile.ZipFile(root/"unsupported.zip", "w", compression=zipfile.ZIP_BZIP2) as z:
        z.writestr("entry", b"test")
    run(root/"unsupported.zip", root/"unsupported-output.zip", False)

print("lossless ZIP optimization tests passed")
