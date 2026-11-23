"""
Builds a standalone Terrano executable with Nuitka (no Python needed on the user's machine; Terrano's own
modules are compiled to C, so no .py/.pyc of them is shipped).

    python packaging/build.py               # CPU build -> dist/<platform>/terrano/
    python packaging/build.py --gpu         # also bundle CuPy + the CUDA runtime/NVRTC (pip install -r
                                            #   packaging/requirements-gpu.txt first; users need only a driver)
    python packaging/build.py --examples    # copy the example projects next to the executable
    python packaging/build.py --zip         # also write dist/terrano-<platform>.zip

Run it on each target OS (Nuitka can't cross-compile). Needs: pip install nuitka ordered-set zstandard,
and a C compiler (MSVC on Windows; gcc + patchelf on Linux).
"""
import argparse
import os
import platform
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, "dist")
NAME = "terrano"

# Source data read through __file__ at run time (kept at the same relative paths in the build)
DATA_DIRS = ["src/settlements/templates"]
DATA_FILES = ["src/trees/cards.json", "src/ui/terrano.png"]

# Imported by name at run time, so Nuitka can't see them
MODULES = ["vispy.app.backends._pyqt6", "vispy.gloo.gl.gl2"]
PACKAGES = ["glcontext", "src"]       # glcontext: moderngl's per-platform context modules
PACKAGE_DATA = ["vispy"]              # shaders, fonts, colour maps

# Not needed at run time (keeps the build smaller)
NO_FOLLOW = ["tests", "examples", "src.settlements.make_templates", "IPython", "matplotlib", "tkinter",
             "pytest", "jupyter", "notebook", "PyQt6.QtWebEngineWidgets", "PyQt6.QtWebEngineCore",
             "PyQt6.QtQml", "PyQt6.QtQuick", "PyQt6.QtMultimedia", "PyQt6.QtBluetooth"]
GPU_PACKAGES = ["cupy", "cupyx", "cupy_backends", "fastrlock"]
# cupy imports all of cupyx (e.g. profiler) and cupy.testing when it loads; Nuitka's anti-bloat rule replacing
# "from cupy import testing" with None breaks cupy 13 (testing.__dict__), so --noinclude-pytest-mode=allow keeps it
GPU_FLAGS = ["--noinclude-pytest-mode=allow"]
# The only CUDA libraries Terrano needs (it uses kernels, reductions and cupyx.scipy.ndimage: no cuBLAS/cuFFT/
# cuRAND), from NVIDIA's pip packages (nvidia-cuda-runtime-cu12, nvidia-cuda-nvrtc-cu12)
CUDA_PACKAGES = ["cuda_runtime", "cuda_nvrtc"]


def copy_examples(dest):
    """The example projects without their build scripts. Only files tracked by git are copied, so
    local-only examples never ship (falls back to the whole folder outside a git checkout)."""
    src = os.path.join(ROOT, "examples")
    try:
        files = subprocess.run(["git", "ls-files", "-z", "examples"], cwd=ROOT, check=True,
                               capture_output=True).stdout.decode("utf-8").split("\0")
    except (OSError, subprocess.CalledProcessError):
        shutil.copytree(src, dest, ignore=shutil.ignore_patterns("*.py", "__pycache__"))
        return
    for rel in files:
        if not rel or rel.endswith(".py"):
            continue
        target = os.path.join(dest, os.path.relpath(rel, "examples"))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, rel), target)


def platform_tag():
    system = {"Windows": "windows", "Linux": "linux", "Darwin": "macos"}.get(platform.system(), platform.system())
    return f"{system}-{platform.machine().lower().replace('amd64', 'x86_64')}"


BUILD = os.path.join(ROOT, "build", "nuitka-" + platform_tag())


def make_icon():
    """The app icon (src/ui/terrano.png) as a multi-size .ico for the Windows executable."""
    from PIL import Image
    os.makedirs(BUILD, exist_ok=True)
    png = os.path.join(ROOT, "src", "ui", "terrano.png")
    ico = os.path.join(BUILD, "terrano.ico")
    Image.open(png).save(ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return ico, png


def qt_plugins():
    """The Qt plugin families Terrano uses that this platform's Qt wheel ships (Linux has no "styles")."""
    import PyQt6
    base = os.path.join(os.path.dirname(PyQt6.__file__), "Qt6", "plugins")
    wanted = ["platforms", "platformthemes", "imageformats", "iconengines", "styles", "xcbglintegrations",
              "egldeviceintegrations", "wayland-shell-integration", "wayland-graphics-integration-client",
              "wayland-decoration-client"]
    return [f for f in wanted if os.path.isdir(os.path.join(base, f))]


def copy_cuda(out):
    """The CUDA runtime and NVRTC into <out>/cuda/bin (Windows) or /lib (Linux), where backend.py finds them."""
    import importlib.util
    spec = importlib.util.find_spec("nvidia")
    if spec is None:
        sys.exit("--gpu needs the CUDA pip packages: pip install -r packaging/requirements-gpu.txt")
    windows = platform.system() == "Windows"
    dst = os.path.join(out, "cuda", "bin" if windows else "lib")
    os.makedirs(dst, exist_ok=True)
    for root in spec.submodule_search_locations:
        for pkg in CUDA_PACKAGES:
            src = os.path.join(root, pkg, "bin" if windows else "lib")
            if not os.path.isdir(src):
                continue
            for name in os.listdir(src):
                if name.endswith(".dll") if windows else ".so" in name:
                    shutil.copy2(os.path.join(src, name), dst)
    # Runtime headers (cuda_fp16.h needs them since CUDA 12.2); backend.py points CuPy at them
    for root in spec.submodule_search_locations:
        inc = os.path.join(root, "cuda_runtime", "include")
        if os.path.isdir(inc):
            shutil.copytree(inc, os.path.join(out, "cuda", "include"), dirs_exist_ok=True)
    copied = sorted(os.listdir(dst))
    if not any("nvrtc" in n for n in copied) or not any("cudart" in n for n in copied)             or not os.path.isfile(os.path.join(out, "cuda", "include", "cuda_fp16.h")):
        sys.exit(f"CUDA runtime/NVRTC not found in the nvidia pip packages (got {copied})")
    print("Bundled CUDA:", ", ".join(copied))


def version():
    """__version__ from src/version.py, read as text so the build doesn't import Terrano."""
    import re
    with open(os.path.join(ROOT, "src", "version.py"), encoding="utf-8") as f:
        return re.search(r'__version__\s*=\s*"([^"]+)"', f.read()).group(1)


def nuitka_command(args, ico, png):
    cmd = [sys.executable, "-m", "nuitka", os.path.join(ROOT, "main.py"),
           "--standalone", "--assume-yes-for-downloads",
           f"--output-dir={BUILD}", f"--output-filename={NAME}",
           "--enable-plugin=pyqt6", "--include-qt-plugins=" + ",".join(qt_plugins()),
           "--product-name=Terrano", "--file-description=Terrano terrain editor",
           "--company-name=Terrano", f"--product-version={version()}",
           "--python-flag=no_docstrings"]
    if args.jobs:
        cmd.append(f"--jobs={args.jobs}")
    for d in DATA_DIRS:
        cmd.append(f"--include-data-dir={os.path.join(ROOT, d)}={d}")
    for f in DATA_FILES:
        cmd.append(f"--include-data-files={os.path.join(ROOT, f)}={f}")
    cmd += [f"--include-module={m}" for m in MODULES]
    cmd += [f"--include-package={p}" for p in PACKAGES]
    cmd += [f"--include-package-data={p}" for p in PACKAGE_DATA]
    cmd += [f"--nofollow-import-to={m}" for m in NO_FOLLOW]
    if args.gpu:
        cmd += [f"--include-package={p}" for p in GPU_PACKAGES] + ["--include-package-data=cupy"]
        cmd += GPU_FLAGS
    else:
        cmd += [f"--nofollow-import-to={m}" for m in GPU_PACKAGES]
    if platform.system() == "Windows":
        # attach: no console window from Explorer, but logs still show when started from a terminal
        cmd += ["--windows-console-mode=attach", f"--windows-icon-from-ico={ico}"]
    return cmd


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gpu", action="store_true", help="bundle CuPy (CUDA) for GPU processing")
    ap.add_argument("--examples", action="store_true", help="copy the example projects into the build")
    ap.add_argument("--zip", action="store_true", help="also write dist/terrano-<platform>.zip")
    ap.add_argument("--jobs", type=int, default=0, help="parallel C compiler jobs (default: all cores)")
    args = ap.parse_args()

    if args.gpu:
        import importlib.util
        for mod in ("cupy", "nvidia"):
            if importlib.util.find_spec(mod) is None:
                sys.exit(f"--gpu: '{mod}' is missing; pip install -r packaging/requirements-gpu.txt")
    ico, png = make_icon()
    cmd = nuitka_command(args, ico, png)
    print(" ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=ROOT)

    tag = platform_tag() + ("-gpu" if args.gpu else "")
    out = os.path.join(DIST, tag, NAME)
    if os.path.isdir(out):
        shutil.rmtree(out)
    shutil.move(os.path.join(BUILD, "main.dist"), out)
    if args.gpu:
        copy_cuda(out)
    for doc in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copy2(os.path.join(ROOT, doc), out)
    if args.examples:
        copy_examples(os.path.join(out, "examples"))
    print(f"\nBuilt {out}")
    if args.zip:
        archive = shutil.make_archive(os.path.join(DIST, f"{NAME}-{tag}"), "zip", os.path.dirname(out), NAME)
        print(f"Wrote {archive}")


if __name__ == "__main__":
    main()
