"""Knit Android asset contract shared by the repository and APK validators."""
from pathlib import Path
import xml.etree.ElementTree as ET

DENSITIES = {"mdpi": 1, "hdpi": 1.5, "xhdpi": 2, "xxhdpi": 3, "xxxhdpi": 4}
LAYERS = ("background", "foreground", "monochrome")
RESOURCE_PATHS = tuple(
    path for density in DENSITIES for path in (
        *(f"drawable-{density}/knit_launcher_{layer}.png" for layer in LAYERS),
        f"mipmap-{density}/knit_launcher.png",
    )
) + ("mipmap-anydpi-v26/knit_launcher.xml", "mipmap-anydpi-v33/knit_launcher.xml")
ANDROID = "{http://schemas.android.com/apk/res/android}"

def validate_artwork(root: Path) -> None:
    from PIL import Image

    files = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    assert files == set(RESOURCE_PATHS), (root, sorted(set(RESOURCE_PATHS)-files), sorted(files-set(RESOURCE_PATHS)))
    for density, scale in DENSITIES.items():
        for layer in LAYERS:
            path = root / f"drawable-{density}/knit_launcher_{layer}.png"
            with Image.open(path) as source:
                im = source.convert("RGBA")
                size = round(108*scale)
                assert im.size == (size,size), path
                alpha = im.getchannel("A")
                if layer == "background":
                    assert alpha.getextrema() == (255,255), path
                else:
                    assert alpha.getextrema() == (0,255), path
                    # One target-pixel tolerance for the final resampling kernel.
                    max_radius = 33*scale + 1
                    for y in range(size):
                        for x in range(size):
                            if alpha.getpixel((x,y)) >= 128:
                                assert (x+.5-size/2)**2+(y+.5-size/2)**2 <= max_radius**2, path
                    if layer == "monochrome":
                        # All visible pixels must be white; Android applies tint.
                        assert all(r==g==b==255 for r,g,b,a in im.getdata() if a>=128), path
        with Image.open(root/f"mipmap-{density}/knit_launcher.png") as legacy:
            size=round(48*scale)
            assert legacy.size == (size,size)
            assert legacy.convert("RGBA").getchannel("A").getextrema() == (0,255)
    for api in (26,33):
        path=root/f"mipmap-anydpi-v{api}/knit_launcher.xml"
        xml=ET.parse(path).getroot()
        expected={"background":"@drawable/knit_launcher_background","foreground":"@drawable/knit_launcher_foreground"}
        if api==33:expected["monochrome"]="@drawable/knit_launcher_monochrome"
        assert xml.tag=="adaptive-icon"
        assert {n.tag:n.get(ANDROID+"drawable") for n in xml}==expected, path
