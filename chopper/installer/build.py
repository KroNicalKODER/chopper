"""Build ChopperSetup-<version>.exe: an embedded Python with Chopper and its packages, wrapped by Inno Setup (chopper.iss).

Run with the project's venv (cwd = chopper/): .\\.venv\\Scripts\\python.exe installer\\build.py [--no-setup]
Everything is written under artifacts/installer/. Versions of packages requirements.txt does not name come from the venv.
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.request
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
CHOPPER = HERE.parent
OUT = CHOPPER.parent / "artifacts" / "installer"
APP = OUT / "app"
RUNTIME = APP / "chopper-runtime"
PYTHON = "3.13.14"
PYTHON_SHA256 = "90b4e5b9898b72d744650524bff92377c367f44bd5fbd09e3148656c080ad907"
ISCC = os.environ.get("CHOPPER_ISCC") or shutil.which("ISCC") or r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
NOT_SHIPPED = ("chopper", "en_core_web_lg", "torch")  # built here; downloaded on first run; unused (a dev leftover)


def run(*argv, **kw):
    subprocess.run([str(a) for a in argv], check=True, **kw)


def runtime() -> None:
    dl = OUT / "dl" / "py.zip"
    if not dl.exists():
        dl.parent.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(f"https://www.python.org/ftp/python/{PYTHON}/python-{PYTHON}-embed-amd64.zip", dl)
    if hashlib.sha256(dl.read_bytes()).hexdigest() != PYTHON_SHA256:
        raise SystemExit(f"{dl} is not Python {PYTHON}")
    with zipfile.ZipFile(dl) as z:
        z.extractall(RUNTIME)
    tag = "python" + "".join(PYTHON.split(".")[:2])
    (RUNTIME / f"{tag}._pth").write_text(f"{tag}.zip\n.\nLib\\site-packages\n..\\chopper-models\nimport site\n")


def packages() -> None:
    site = RUNTIME / "Lib" / "site-packages"
    frozen = subprocess.run([sys.executable, "-m", "pip", "freeze"], check=True, capture_output=True, text=True).stdout
    pins = [ln for ln in frozen.splitlines()
            if re.match(r"[\w.-]+==", ln) and ln.split("==")[0].replace("-", "_").lower() not in NOT_SHIPPED]
    (OUT / "constraints.txt").write_text("\n".join(pins))
    pip = [sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", "--target", site]
    run(*pip, "--only-binary", ":all:", "-c", OUT / "constraints.txt", "-r", CHOPPER / "requirements.txt")
    shutil.rmtree(CHOPPER / "build" / "lib", ignore_errors=True)  # setuptools reuses it and would ship deleted files
    run(*pip, "--no-deps", CHOPPER)
    shutil.rmtree(CHOPPER / "build" / "lib", ignore_errors=True)
    shutil.rmtree(site / "bin", ignore_errors=True)
    next(site.glob("chopper_mcp-*.dist-info/direct_url.json")).unlink()  # names the folder it was built in
    for junk in [*site.rglob("__pycache__"), *site.rglob("tests")]:
        shutil.rmtree(junk, ignore_errors=True)
    # compiled here, or the first start does it (12 s with nothing on screen); hash-based: copying changes no timestamps; -B: what Python loads by itself would be written with this folder in it
    subprocess.run([RUNTIME / "python.exe", "-B", "-m", "compileall", "-q", "-j", "2", "--invalidation-mode", "unchecked-hash",
                    "-s", site, "-p", "site-packages", site])  # a package's own broken sample file is no reason to stop


def extras() -> None:
    (APP / "tiktoken").mkdir()
    run(RUNTIME / "python.exe", "-c", "import tiktoken; tiktoken.get_encoding('cl100k_base')",
        env={**os.environ, "TIKTOKEN_CACHE_DIR": str(APP / "tiktoken")})
    icon = Image.new("RGBA", (256, 256))
    d = ImageDraw.Draw(icon)
    d.rounded_rectangle((0, 0, 255, 255), 52, fill="#ff7a1a")
    for line in ((128, 40, 128, 104), (128, 152, 128, 216), (40, 128, 104, 128), (152, 128, 216, 128)):
        d.line(line, fill="#1a0d00", width=16)
    d.ellipse((104, 104, 152, 152), outline="#1a0d00", width=14)
    icon.save(APP / "chopper.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])


if __name__ == "__main__":
    shutil.rmtree(APP, ignore_errors=True)
    RUNTIME.mkdir(parents=True)
    runtime()
    packages()
    extras()
    run(RUNTIME / "python.exe", "-c", "import chopper.viewer.server, chopper.mcp.server, chopper.testapp.__main__")
    print("app ready:", APP)
    if "--no-setup" not in sys.argv:
        version = tomllib.loads((CHOPPER / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        run(ISCC, "/Q", f"/DVersion={version}", f"/DApp={APP}", f"/O{OUT}", HERE / "chopper.iss")
        print("built:", OUT / f"ChopperSetup-{version}.exe")
