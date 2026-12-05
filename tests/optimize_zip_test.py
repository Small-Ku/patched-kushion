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
from optimize_zip import inventory, parse, native_deflate, extraction_manifest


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

def manifest(value=0, resource=0x010104ea, attr=True):
    strings = ["manifest", "application", "http://schemas.android.com/apk/res/android", "extractNativeLibs"]
    pool = b""
    offsets = []
    for text in strings:
        offsets.append(len(pool))
        encoded = text.encode()
        pool += bytes([len(text), len(encoded)]) + encoded + b"\0"
    pool += bytes((-len(pool)) % 4)
    table = struct.pack("<HHI5I", 1, 28, 28 + 4*len(strings) + len(pool), len(strings), 0, 256, 28+4*len(strings), 0) + struct.pack("<4I", *offsets) + pool
    table += struct.pack("<HHI4I", 0x180, 8, 24, 0, 0, 0, resource)
    def start(name, attrs=b""):
        return struct.pack("<HHI4I6H", 0x102, 16, 36+len(attrs), 1, 0xffffffff, 0xffffffff, name, 20, 20, len(attrs)//20, 0, 0, 0) + attrs
    def end(name):
        return struct.pack("<HHI4I", 0x103, 16, 24, 1, 0xffffffff, 0xffffffff, name)
    attrs = struct.pack("<IIIHBBI", 2, 3, 0xffffffff, 8, 0, 0x12, value) if attr else b""
    chunks = table + start(0) + start(1, attrs) + end(1) + end(0)
    return struct.pack("<HHI", 3, 8, 8+len(chunks)) + chunks


with tempfile.TemporaryDirectory() as d:
    root = Path(d)
    for desc in (False, True):
        for value, resource, attr, expected in [(0, 0x010104ea, True, True), (0xffffffff, 0x010104ea, True, True), (0, 0, True, False), (0, 0x010104ea, False, False)]:
            src, dest = root/'in.apk', root/'out.apk'
            data = manifest(value, resource, attr)
            buffer = NonSeekable() if desc else src
            with zipfile.ZipFile(buffer, 'w') as z:
                z.writestr('AndroidManifest.xml', data, compress_type=zipfile.ZIP_DEFLATED)
                z.writestr('lib/arm64-v8a/test.so', b'\x7fELF' + bytes(16000))
                z.writestr('assets/test.so', bytes(16000))
                z.writestr('resources.arsc', b'table')
                z.writestr('classes.dex', bytes(6000), compress_type=zipfile.ZIP_DEFLATED)
            if desc:
                src.write_bytes(buffer.getvalue())
            native_deflate(src,dest)
            with zipfile.ZipFile(src) as a, zipfile.ZipFile(dest) as b:
                assert a.namelist()==b.namelist()
                assert all(a.read(n)==b.read(n) for n in a.namelist() if n!='AndroidManifest.xml')
                assert b.getinfo('lib/arm64-v8a/test.so').compress_type == (8 if expected else 0)
                assert b.getinfo('assets/test.so').compress_type == 0
                assert b.read('AndroidManifest.xml') == (manifest(0xffffffff) if expected else data)
            if expected:
                assert dest.stat().st_size < src.stat().st_size
                repeat=root/'repeat.apk'; native_deflate(dest,repeat); assert repeat.read_bytes()==dest.read_bytes()
            else:
                assert dest.read_bytes()==src.read_bytes()
            original, updated = src.read_bytes(),dest.read_bytes()
            orig = parse(original)[0]; new = parse(updated)[0]
            for a,b in zip(orig[2:],new[2:]):
                assert original[a[2]:a[4]]==updated[b[2]:b[4]]
    # A universal APK may contain several architectures. Compression is
    # independent of the selected build architecture and app identity.
    abis = ('arm64-v8a','armeabi-v7a','armeabi','x86','x86_64','mips','mips64','riscv64')
    with zipfile.ZipFile(root/'universal.apk','w') as z:
        z.writestr('AndroidManifest.xml',manifest())
        for abi in abis:
            z.writestr(f'lib/{abi}/test.so',b'\x7fELF'+bytes(16000))
        z.writestr('lib/x86_64/existing.so',b'\x7fELF'+bytes(16000),compress_type=8)
        z.writestr('assets/lib/libs.spo',bytes(16000))
    native_deflate(root/'universal.apk',root/'universal-output.apk')
    with zipfile.ZipFile(root/'universal.apk') as a, zipfile.ZipFile(root/'universal-output.apk') as b:
        assert all(b.getinfo(f'lib/{abi}/test.so').compress_type==8 for abi in abis)
        assert all(a.read(n)==b.read(n) for n in a.namelist() if n!='AndroidManifest.xml')
        assert b.getinfo('assets/lib/libs.spo').compress_type==0

    # The pre-sign patch output may retain stale JAR metadata. It is not
    # rewritten here; the existing final signer owns signature replacement.
    with zipfile.ZipFile(root/'stale.apk','w') as z:
        z.writestr('AndroidManifest.xml',manifest())
        z.writestr('META-INF/CERT.SF',b'stale signature')
        z.writestr('lib/arm64-v8a/test.so',b'\x7fELF'+bytes(16000))
    native_deflate(root/'stale.apk',root/'stale-output.apk')
    with zipfile.ZipFile(root/'stale-output.apk') as z:
        assert z.read('META-INF/CERT.SF')==b'stale signature'
    raw=(root/'stale.apk').read_bytes()
    _,_,start,end=parse(raw)
    mark=b'APK Sig Block 42'
    signed=bytearray(raw[:start]+mark+raw[start:])
    struct.pack_into('<I',signed,end+len(mark)+16,start+len(mark))
    (root/'signed.apk').write_bytes(signed)
    try:
        native_deflate(root/'signed.apk',root/'rejected.apk')
    except ValueError:
        assert not (root/'rejected.apk').exists()
    else:
        raise AssertionError('signed APK accepted')

print("lossless ZIP optimization tests passed")
