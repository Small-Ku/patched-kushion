"""Generate one app from the pinned artwork sources."""
import argparse
import hashlib
import json
import shutil
import subprocess
import tomllib
import urllib.request
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
def main():
    p=argparse.ArgumentParser()
    p.add_argument("app",choices=["tube","music","photos","instagram","messenger"])
    p.add_argument("--textures",type=Path,required=True,help="Shared, explicit cache directory")
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--blender",default="blender")
    p.add_argument("--fetch",action="store_true",help="Opt in to download missing pinned CC0 maps")
    p.add_argument("--preview",action="store_true")
    a=p.parse_args()
    if a.output.exists() and any(a.output.iterdir()):
        raise SystemExit("Output directory not empty")
    a.textures.mkdir(parents=True,exist_ok=True)
    for item in json.loads((ROOT/"materials.json").read_text())["files"]:
        path=a.textures/item["name"]
        if not path.exists():
            if not a.fetch:raise SystemExit("Missing map: "+str(path)+"; supply --fetch explicitly")
            tmp=path.with_suffix(".download")
            if tmp.exists():raise SystemExit("Download staging file already exists: "+str(tmp))
            with urllib.request.urlopen(item["url"],timeout=60) as src,tmp.open("xb") as dst:
                shutil.copyfileobj(src,dst)
            if hashlib.md5(tmp.read_bytes()).hexdigest()!=item["md5"]:
                raise SystemExit("Downloaded map checksum mismatch: "+str(tmp))
            tmp.replace(path)
        if hashlib.md5(path.read_bytes()).hexdigest()!=item["md5"]:
            raise SystemExit("Map checksum mismatch: "+str(path))
    version=subprocess.check_output([a.blender,"--version"],text=True).splitlines()[0]
    expected="Blender "+tomllib.loads((ROOT/"studio.toml").read_text())["renderer"]["version"]
    if version!=expected:
        raise SystemExit("Artwork renderer requires "+expected+"; found "+version)
    a.output.mkdir(parents=True,exist_ok=True)
    renders=a.output/"renders"
    subprocess.run([a.blender,"-b","--factory-startup","--python-exit-code","1","--python",str(ROOT/"generator/render.py"),"--","--app",a.app,"--textures",str(a.textures.resolve()),"--output",str(renders.resolve()),"--resolution","540" if a.preview else "1080","--samples","32" if a.preview else "64"],check=True)
    import sys
    subprocess.run([sys.executable,str(ROOT/"generator/export.py"),"--app",a.app,"--renders",str(renders),"--output",str(a.output/"export")]+(["--preview-only"] if a.preview else []),check=True)
if __name__=="__main__":main()
