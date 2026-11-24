"""
Builds a standalone Terrano folder with PyInstaller (Python, the libraries and Terrano's bytecode; no Python
needed on the user's machine).

    python packaging/build.py               # CPU build -> dist/<platform>/terrano/
    python packaging/build.py --gpu         # also bundle CuPy + the CUDA runtime/NVRTC (pip install -r
                                            #   packaging/requirements-gpu.txt first; users need only a driver)
    python packaging/build.py --examples    # copy the example projects next to the executable
    python packaging/build.py --zip         # also write dist/terrano-<platform>.zip

Run it on each target OS (PyInstaller can't cross-build). Needs: pip install -r packaging/requirements.txt
(on Linux also binutils, for objdump).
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

# Imported by name at run time, so PyInstaller can't see them
# QtMultimedia / QtSpatialAudio play the Real preview's ambient sound (FFmpeg plugin comes with the Qt hook)
MODULES = ["vispy.app.backends._pyqt6", "vispy.gloo.gl.gl2", "PyQt6.QtMultimedia", "PyQt6.QtSpatialAudio"]
PACKAGES = ["glcontext", "src"]       # glcontext: moderngl's per-platform context modules
PACKAGE_DATA = ["vispy"]              # shaders, fonts, colour maps

# Not needed at run time (keeps the build smaller)
EXCLUDE = ["tests", "examples", "src.settlements.make_templates", "IPython", "matplotlib", "tkinter",
           "pytest", "jupyter", "notebook", "PyQt6.QtWebEngineWidgets", "PyQt6.QtWebEngineCore",
           "PyQt6.QtQml", "PyQt6.QtQuick", "PyQt6.QtBluetooth"]
# SciPy subpackages Terrano never imports (it uses ndimage, interpolate, sparse, spatial and what they pull in)
EXCLUDE += [f"scipy.{p}" for p in ("cluster", "datasets", "differentiate", "fftpack", "integrate", "io", "misc",
                                   "odr", "signal", "stats")]
# cupy imports all of cupyx (e.g. profiler) and cupy.testing when it loads, and compiles kernels against the
# headers in its package data
GPU_PACKAGES = ["cupy", "cupyx", "cupy_backends", "fastrlock"]
# The only CUDA libraries Terrano needs (it uses kernels, reductions and cupyx.scipy.ndimage: no cuBLAS/cuFFT/
# cuRAND), from NVIDIA's pip packages (nvidia-cuda-runtime-cu12, nvidia-cuda-nvrtc-cu12). copy_cuda puts them
# where backend.py looks, so PyInstaller's own nvidia hooks are kept out.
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


BUILD = os.path.join(ROOT, "build", "pyinstaller-" + platform_tag())


def version():
    """__version__ from src/version.py, read as text so the build doesn't import Terrano."""
    import re
    with open(os.path.join(ROOT, "src", "version.py"), encoding="utf-8") as f:
        return re.search(r'__version__\s*=\s*"([^"]+)"', f.read()).group(1)


def make_icon():
    """The app icon (src/ui/terrano.png) as a multi-size .ico for the Windows executable."""
    from PIL import Image
    ico = os.path.join(BUILD, "terrano.ico")
    Image.open(os.path.join(ROOT, "src", "ui", "terrano.png")).save(
        ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return ico


def make_version_file():
    """The Windows version resource (Properties > Details), in PyInstaller's VSVersionInfo format."""
    v = version()
    nums = tuple(([int(p) for p in v.split(".") if p.isdigit()] + [0, 0, 0, 0])[:4])
    strings = {"CompanyName": "Terrano", "FileDescription": "Terrano terrain editor", "ProductName": "Terrano",
               "FileVersion": v, "ProductVersion": v, "OriginalFilename": f"{NAME}.exe", "InternalName": NAME}
    text = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={nums}, prodvers={nums}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
                    subtype=0x0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904B0', [{", ".join(f"StringStruct({k!r}, {s!r})" for k, s in strings.items())}])]),
        VarFileInfo([VarStruct('Translation', [1033, 1200])])])
"""
    path = os.path.join(BUILD, "version_info.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def copy_cuda(internal):
    """The CUDA runtime and NVRTC into _internal/cuda/bin (Windows) or /lib (Linux), where backend.py finds
    them (three folders above src/core/backend.py)."""
    import importlib.util
    spec = importlib.util.find_spec("nvidia")
    if spec is None:
        sys.exit("--gpu needs the CUDA pip packages: pip install -r packaging/requirements-gpu.txt")
    windows = platform.system() == "Windows"
    dst = os.path.join(internal, "cuda", "bin" if windows else "lib")
    os.makedirs(dst, exist_ok=True)
    for root in spec.submodule_search_locations:
        for pkg in CUDA_PACKAGES:
            src = os.path.join(root, pkg, "bin" if windows else "lib")
            if not os.path.isdir(src):
                continue
            for name in os.listdir(src):
                # ".alt" NVRTC: the same compiler built another way (~100 MB); CuPy loads the plain one
                if ".alt." in name:
                    continue
                if name.endswith(".dll") if windows else ".so" in name:
                    shutil.copy2(os.path.join(src, name), dst)
    # Runtime headers (cuda_fp16.h needs them since CUDA 12.2); backend.py points CuPy at them
    for root in spec.submodule_search_locations:
        inc = os.path.join(root, "cuda_runtime", "include")
        if os.path.isdir(inc):
            shutil.copytree(inc, os.path.join(internal, "cuda", "include"), dirs_exist_ok=True)
    copied = sorted(os.listdir(dst))
    if not any("nvrtc" in n for n in copied) or not any("cudart" in n for n in copied) \
            or not os.path.isfile(os.path.join(internal, "cuda", "include", "cuda_fp16.h")):
        sys.exit(f"CUDA runtime/NVRTC not found in the nvidia pip packages (got {copied})")
    print("Bundled CUDA:", ", ".join(copied))


def drop_toolkit_cuda(internal):
    """PyInstaller follows CuPy's extension modules to any CUDA Toolkit on the build machine's PATH and copies
    its libraries (cuSPARSE, cuRAND: ~220 MB). Terrano doesn't use them and the CI has no toolkit, so builds
    ship only copy_cuda's runtime and NVRTC."""
    import re
    pattern = re.compile(r"^(lib)?(cu(blas|blasLt|dart|fft|rand|solver|sparse|tensor|dnn)|nvrtc|nvJitLink)", re.I)
    for name in os.listdir(internal):
        if pattern.match(name) and (name.endswith(".dll") or ".so" in name):
            os.remove(os.path.join(internal, name))
            print("Dropped", name)


def pyinstaller_command(args):
    sep = os.pathsep
    cmd = [sys.executable, "-m", "PyInstaller", os.path.join(ROOT, "main.py"),
           "--noconfirm", "--onedir", f"--name={NAME}",
           f"--distpath={os.path.join(BUILD, 'dist')}", f"--workpath={os.path.join(BUILD, 'work')}",
           f"--specpath={BUILD}", f"--paths={ROOT}"]
    for d in DATA_DIRS:
        cmd.append(f"--add-data={os.path.join(ROOT, d)}{sep}{d}")
    for f in DATA_FILES:
        cmd.append(f"--add-data={os.path.join(ROOT, f)}{sep}{os.path.dirname(f)}")
    cmd += [f"--hidden-import={m}" for m in MODULES]
    cmd += [f"--collect-submodules={p}" for p in PACKAGES]
    cmd += [f"--collect-data={p}" for p in PACKAGE_DATA]
    cmd += [f"--exclude-module={m}" for m in EXCLUDE + ["nvidia"]]
    if args.gpu:
        cmd += [f"--collect-submodules={p}" for p in GPU_PACKAGES] + ["--collect-data=cupy"]
    else:
        cmd += [f"--exclude-module={m}" for m in GPU_PACKAGES]
    if platform.system() == "Windows":
        # No console window; main.py attaches to the terminal it was started from, so logs still show there
        cmd += ["--windowed", f"--icon={make_icon()}", f"--version-file={make_version_file()}"]
    return cmd


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gpu", action="store_true", help="bundle CuPy (CUDA) for GPU processing")
    ap.add_argument("--examples", action="store_true", help="copy the example projects into the build")
    ap.add_argument("--zip", action="store_true", help="also write dist/terrano-<platform>.zip")
    args = ap.parse_args()

    if args.gpu:
        import importlib.util
        for mod in ("cupy", "nvidia"):
            if importlib.util.find_spec(mod) is None:
                sys.exit(f"--gpu: '{mod}' is missing; pip install -r packaging/requirements-gpu.txt")
    os.makedirs(BUILD, exist_ok=True)
    cmd = pyinstaller_command(args)
    print(" ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, cwd=ROOT)

    tag = platform_tag() + ("-gpu" if args.gpu else "")
    out = os.path.join(DIST, tag, NAME)
    if os.path.isdir(out):
        shutil.rmtree(out)
    shutil.move(os.path.join(BUILD, "dist", NAME), out)
    drop_toolkit_cuda(os.path.join(out, "_internal"))
    if args.gpu:
        copy_cuda(os.path.join(out, "_internal"))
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
