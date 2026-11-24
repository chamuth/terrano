
import sys
import os


def _attach_console():
    """The Windows build has no console window (PyInstaller --windowed, so sys.stdout is None): print into the
    terminal it was started from, if any, and discard output otherwise."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False) or sys.stdout is not None:
        return
    import ctypes
    if ctypes.windll.kernel32.AttachConsole(-1):        # ATTACH_PARENT_PROCESS
        sys.stdout = sys.stderr = open("CONOUT$", "w", buffering=1, encoding="utf-8", errors="replace")
    else:
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")


_attach_console()

from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt

# Check for --no-cuda argument early to configure backend before imports
if "--no-cuda" in sys.argv:
    os.environ["TERRANO_NO_CUDA"] = "1"
    sys.argv.remove("--no-cuda")
    print("Launching with CUDA disabled (CPU only mode).")

from src.ui.editor_window import EditorWindow


def self_test(report_path=None):
    """terrano --self-test [report.txt]: checks a build (imports, bundled data, the compute backend) without
    opening a window; writes a report and exits 1 on failure. The CI runs it on every executable."""
    import traceback
    lines, ok = [], True
    try:
        from src.core import backend
        from src.core.scene import TerrainEntity, GeneratorEntity
        lines.append(f"backend: {backend.get_backend().__name__}")
        a = backend.xp.arange(256 * 256, dtype=backend.xp.float32).reshape(256, 256)
        lines.append(f"kernel: {float(backend.to_cpu(backend.ndimage.gaussian_filter(a, 2.0)).sum()):.6g}")
        root = TerrainEntity()
        root.add_child(GeneratorEntity("Noise"))
        hm, _ = root.process(backend.xp.zeros((128, 128), dtype=backend.xp.float32), None, 1000.0, 0)
        lines.append(f"pipeline: {float(backend.to_cpu(hm).std()):.6g}")
        # Data files read through __file__
        import json
        from src.settlements import lots
        from src.trees.species import CARDS_FILE
        from src.ui import icons
        with open(CARDS_FILE, encoding="utf-8") as f:
            cards = json.load(f)
        if not lots.builtin_templates() or not cards or not os.path.isfile(icons.APP_ICON):
            raise FileNotFoundError("bundled data files are missing")
        lines.append(f"data: {len(lots.builtin_templates())} lot templates, {len(cards)} card sets, app icon")
        # The Real preview's renderer (moderngl + glcontext); machines without OpenGL (CI runners) skip it
        import moderngl
        from src.preview import render  # noqa: F401
        try:
            ctx = moderngl.create_standalone_context(require=330)
        except Exception as e:
            lines.append(f"opengl: unavailable ({str(e).splitlines()[0] if str(e) else type(e).__name__})")
        else:
            lines.append(f"opengl: {ctx.info['GL_RENDERER']}")
            ctx.release()
        # The Real preview's ambient sound (an output device is optional, the modules are not)
        from PyQt6 import QtMultimedia, QtSpatialAudio  # noqa: F401
        lines.append("audio: QtMultimedia + QtSpatialAudio")
    except Exception:
        ok = False
        lines.append(traceback.format_exc())
    lines.append("OK" if ok else "FAILED")
    text = "\n".join(lines)
    print(text)
    if report_path:
        with open(report_path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    sys.exit(0 if ok else 1)


def main():
    if "--self-test" in sys.argv:
        i = sys.argv.index("--self-test")
        self_test(sys.argv[i + 1] if i + 1 < len(sys.argv) else None)
    if sys.platform == "win32":
        # Own taskbar group, so Windows shows Terrano's icon instead of python.exe's
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Terrano.Editor")
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    app = QApplication(sys.argv)
    app.setApplicationName("Terrano")
    from src.ui.theme import apply_theme
    from src.ui import icons
    apply_theme(app)
    app.setWindowIcon(icons.app_icon())
    window = EditorWindow()
    window.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
