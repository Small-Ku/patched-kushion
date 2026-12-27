"""Compose a verified render pair and export Android launcher resources.

Use the locked repository pixi Python environment. No Blender dependency in
the runtime APK build. The output directory must be new or empty.
"""
import argparse
import hashlib
import json
import random
import tomllib
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageChops, ImageStat

ROOT = Path(__file__).resolve().parents[1]
DENSITIES = {"mdpi":1, "hdpi":1.5, "xhdpi":2, "xxhdpi":3, "xxxhdpi":4}
A = 'http://schemas.android.com/apk/res/android'

def retro_camera(size):
    """Original flat camera illustration; no upstream bitmap or logo text."""
    # Entire 108dp layer: camera body extends behind the launcher mask.
    rng=random.Random(2711)
    im=Image.new("RGB",(size,size),(129,87,63))
    # Subtle leather grain, deterministic, no baked physical volume.
    noise=Image.frombytes("L",(size,size),bytes(max(0,min(255,128+int(rng.gauss(0,15)))) for _ in range(size*size)))
    noise=noise.filter(ImageFilter.GaussianBlur(.55*size/1080))
    r,g,b=im.split()
    delta=noise.point(lambda x: int(128+(x-128)*.65))
    im=Image.merge("RGB",tuple(ImageChops.add(ch,delta,scale=1.,offset=-128) for ch in (r,g,b)))
    d=ImageDraw.Draw(im)
    def box(x0,y0,x1,y1):return tuple(round(v*size/108) for v in (x0,y0,x1,y1))
    d.rectangle(box(0,43,108,108),fill="#D9C6AE")
    d.rectangle(box(0,42,108,43),fill="#967A60")
    # Extend the red band to the full layer's left edge; all bands
    # run from the top edge to the camera body's horizontal division.
    # Red has extra bleed at the left to compensate for launcher masks.
    # Visible widths: red 10, yellow 8.5, green 8, blue 7 dp
    # in the central 72dp viewport.
    for x0,x1,c in ((0,28,"#DC4740"),(28,36.5,"#E9AF43"),
                    (36.5,44.5,"#7EAC64"),(44.5,51.5,"#4A89B8")):
        d.rectangle(box(x0,0,x1,43),fill=c)
    return im.convert("RGBA")

def bake_background(shadow, size, style, studio, background_color=None):
    if style=="retro-camera":
        bg=retro_camera(size)
    else:
        bg=Image.new("RGBA",(size,size),"#"+(background_color or studio["canvas"]["background"]))
    soft=studio["shadow"]["soften_pixels"]
    shade=shadow.resize((soft,soft),Image.Resampling.BICUBIC).resize((size,size),Image.Resampling.BICUBIC)
    shade.putalpha(shade.getchannel("A").point(lambda a: round(a*studio["shadow"]["opacity"])))
    return Image.alpha_composite(bg,shade)

def safe_radius(fg):
    alpha=fg.getchannel("A")
    size=fg.width
    max2=0.
    data=alpha.load()
    for y in range(size):
        for x in range(size):
            if data[x,y]>=128:
                r2=(x+.5-size/2)**2+(y+.5-size/2)**2
                max2=max(max2,r2)
    return max2**.5*108/size

def monochrome_mask(app, alpha, recipe, studio):
    size=alpha.width
    mask=alpha.filter(ImageFilter.GaussianBlur(size/108*.18)).point(lambda x: 255 if x>=128 else 0)
    if app=="instagram":
        # A retro camera silhouette is more recognizable in themed mode than
        # a standalone lens. Deliberately exclude all shading and leather.
        mask=Image.new("L",alpha.size)
        draw=ImageDraw.Draw(mask)
        def box(*coords):return tuple(round(v*size/108) for v in coords)
        draw.rounded_rectangle(box(29,29,79,79),radius=round(size*9/108),fill=255)
        draw.ellipse(box(42,42,66,66),fill=0)
    return mask

def write_xml(path, body):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text('<?xml version="1.0" encoding="utf-8"?>\n'+body+'\n',encoding="utf-8")

def save(im,path):
    path.parent.mkdir(parents=True,exist_ok=True)
    im.save(path,optimize=True)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--app",required=True)
    p.add_argument("--renders",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--preview-only",action="store_true")
    a=p.parse_args()
    studio=tomllib.loads((ROOT/"studio.toml").read_text())
    recipe=tomllib.loads((ROOT/"recipes"/(a.app+".toml")).read_text())
    fg=Image.open(a.renders/"foreground.png").convert("RGBA")
    sh=Image.open(a.renders/"shadow.png").convert("RGBA")
    assert fg.size==sh.size and fg.width==fg.height
    size=fg.width
    out=a.output
    if out.exists() and any(out.iterdir()):raise SystemExit("Output directory not empty: "+str(out))
    out.mkdir(parents=True,exist_ok=True)
    bg=bake_background(sh,size,recipe.get("background","plain"),studio,recipe.get("background_color"))
    alpha=fg.getchannel("A")
    if a.app in ("tube","messenger","music"):assert alpha.getpixel((size//2,size//2))==0,f"{a.app} hole is not transparent"
    assert alpha.getpixel((0,0))==0 and bg.getchannel("A").getextrema()==(255,255)
    radius=safe_radius(fg)
    if radius>studio["canvas"]["safe_diameter_dp"]/2:raise SystemExit(f"{a.app}: safe zone exceeded: {radius:.3f}dp")
    # A preview and legacy launcher use the visible 72dp viewport, not the
    # full 108dp adaptive layer. Apply a rounded-square mask only to legacy.
    comp=Image.alpha_composite(bg,fg)
    start=round(size/6);end=size-start
    viewport=comp.crop((start,start,end,end))
    v=viewport.width
    mask=Image.new("L",viewport.size)
    ImageDraw.Draw(mask).rounded_rectangle((0,0,v-1,v-1),radius=round(v*.22),fill=255)
    viewport.putalpha(mask)
    save(fg,out/"foreground.png");save(bg,out/"background.png");save(viewport,out/"preview.png")
    if not a.preview_only:
        assert size==studio["canvas"]["master_pixels"],"Full-resolution render required"
        res=out/"res"
        # Monochrome is a simplified silhouette, not a desaturated render.
        # For tube retain the transparent triangular hole and smooth fine fuzz.
        mono_alpha=monochrome_mask(a.app,alpha,recipe,studio)
        mono=Image.new("RGBA",fg.size,"white");mono.putalpha(mono_alpha)
        for density,scale in DENSITIES.items():
            layer=round(108*scale);legacy=round(48*scale)
            for name,im in (("foreground",fg),("background",bg),("monochrome",mono)):
                save(im.resize((layer,layer),Image.Resampling.LANCZOS),res/f"drawable-{density}"/f"knit_launcher_{name}.png")
            save(viewport.resize((legacy,legacy),Image.Resampling.LANCZOS),res/f"mipmap-{density}"/"knit_launcher.png")
        for api in (26,33):
            mono_xml='\n    <monochrome android:drawable="@drawable/knit_launcher_monochrome" />' if api==33 else ''
            write_xml(res/f"mipmap-anydpi-v{api}"/"knit_launcher.xml",f'<adaptive-icon xmlns:android="{A}">\n    <background android:drawable="@drawable/knit_launcher_background" />\n    <foreground android:drawable="@drawable/knit_launcher_foreground" />{mono_xml}\n</adaptive-icon>')
    manifest={"app":a.app,"name":recipe["name"],"radius_dp":round(radius,4),"resolution":size,
              "files":{str(f.relative_to(out)).replace("\\","/"):hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(out.rglob("*")) if f.is_file()}}
    (out/"manifest.json").write_text(json.dumps(manifest,indent=2)+"\n",encoding="utf-8")
    print(json.dumps({"app":a.app,"radius_dp":radius,"files":len(manifest["files"])},ensure_ascii=False))
if __name__=="__main__":main()
