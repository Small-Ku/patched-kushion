import io
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zipfile
import zlib
from unittest.mock import patch

from PIL import Image, PngImagePlugin

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from optimize_png import SIGNATURE, chunks, metadata, optimize_png, pixels, verify_tool
from optimize_zip import optimize, inventory, drawable_png_paths


def chunk(kind, payload):
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind+payload))


def fixture():
    im = Image.new("RGBA", (128,128))
    im.paste((123,45,67,0), (0,0,64,128))
    im.paste((0,127,255,255), (64,0,128,128))
    buf = io.BytesIO()
    info = PngImagePlugin.PngInfo()
    info.add_text("Author", "fixture")
    im.save(buf, format="PNG", compress_level=0, pnginfo=info)
    data = buf.getvalue()
    # Android compiled NinePatch metadata is opaque to the PNG optimizer.
    # Verify retention without relying on a decoder's treatment of this chunk.
    records = chunks(data)
    return SIGNATURE + records[0][2] + chunk(b"npTc", b"fixture-ninepatch") + b"".join(r[2] for r in records[1:])


class TestPNG(unittest.TestCase):
    def test_exact_metadata_and_samples(self):
        verify_tool()
        data = fixture()
        candidate = optimize_png(data)
        self.assertLess(len(candidate), len(data))
        self.assertEqual(metadata(chunks(candidate)), metadata(chunks(data)))
        self.assertEqual(pixels(candidate), pixels(data))

    def test_unknown_and_animated_unchanged(self):
        data = fixture()
        records = chunks(data)
        for name in (b"acTL", b"caBX", b"iDOT", b"zzZZ"):
            candidate = SIGNATURE + records[0][2] + chunk(name, b"opaque") + b"".join(r[2] for r in records[1:])
            self.assertEqual(optimize_png(candidate), candidate)

    def test_drawable_selection(self):
        dump = """
  type drawable.2 id=1b entryCount=2
      resource 0x7f1b0000 drawable.2/icon
        (mdpi) (file) res/a.png type=PNG
        (hdpi) (file) res/b.png type=PNG
  type raw id=13 entryCount=1
      resource 0x7f130000 raw/data
        () (file) res/b.png type=UNKNOWN
  type mipmap id=10 entryCount=1
      resource 0x7f100001 mipmap/icon
        () (file) res/c.png type=PNG
"""
        with patch("optimize_zip.subprocess.check_output", return_value=dump):
            self.assertEqual(drawable_png_paths(Path("fixture.apk"),"aapt2"), {"res/a.png","res/c.png"})

    def test_store_and_deflate_png_with_descriptors(self):
        class NonSeekable(io.BytesIO):
            def seek(self,*args):
                raise OSError("nonseekable")
        data = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for descriptors in (False,True):
                src = root/f"input-{descriptors}.apk"
                dst = root/f"output-{descriptors}.apk"
                buf = NonSeekable() if descriptors else src
                with zipfile.ZipFile(buf,"w") as z:
                    z.writestr("res/a.png", data, compress_type=zipfile.ZIP_STORED)
                    z.writestr("res/b.png", data, compress_type=zipfile.ZIP_DEFLATED,compresslevel=1)
                    z.writestr("res/raw.png", data)
                    z.writestr("assets/c.png", data)
                if descriptors:
                    src.write_bytes(buf.getvalue())
                with patch("optimize_zip.drawable_png_paths", return_value={"res/a.png","res/b.png"}):
                    optimize(src,dst,2,"aapt2")
                with zipfile.ZipFile(src) as a, zipfile.ZipFile(dst) as b:
                    for name in ("res/a.png","res/b.png"):
                        self.assertEqual(a.getinfo(name).compress_type,b.getinfo(name).compress_type)
                        self.assertEqual(pixels(b.read(name)),pixels(data))
                        self.assertEqual(metadata(chunks(b.read(name))),metadata(chunks(data)))
                    self.assertLess(len(b.read("res/a.png")),len(data))
                    self.assertEqual(b.read("res/raw.png"),data)
                    self.assertEqual(b.read("assets/c.png"),data)
                self.assertLess(dst.stat().st_size,src.stat().st_size)

if __name__ == "__main__":
    unittest.main()
