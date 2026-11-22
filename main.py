
import sys
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt
import os

# Check for --no-cuda argument early to configure backend before imports
if "--no-cuda" in sys.argv:
    os.environ["TERRANO_NO_CUDA"] = "1"
    sys.argv.remove("--no-cuda")
    print("Launching with CUDA disabled (CPU only mode).")

from src.ui.editor_window import EditorWindow

def main():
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
