"""A focused, modal progress dialog for long exports that run on a background thread.

    result = run_with_progress(parent, "Create BeamNG Level", "package", job, ready=callable)

`job(progress)` runs off the GUI thread and calls `progress(fraction 0..1, label)` between stages.
`ready()` (optional) is polled on the GUI thread first; the dialog waits ("Waiting for ...") until it
returns True. The job's return value is returned; an exception raised by the job is re-raised here.
The dialog can't be closed while the job runs (the files it writes would be left half-done).
"""
import time

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QProgressBar

from src.ui import icons


class _Job(QThread):
    progress = pyqtSignal(float, str)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self.fn(lambda frac, label: self.progress.emit(float(frac), str(label)))
        except Exception as e:     # re-raised on the GUI thread
            self.error = e


class ExportProgressDialog(QDialog):
    def __init__(self, parent, title, icon_name, fn, ready=None, waiting_text="Waiting for the terrain to finish "
                                                                              "generating..."):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowIcon(icons.icon(icon_name))
        self.setModal(True)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.CustomizeWindowHint | Qt.WindowType.WindowTitleHint)
        self.setMinimumWidth(460)
        self._fn, self._ready, self._waiting_text = fn, ready, waiting_text
        self._job = None
        self._finished = False
        self._frac = 0.0
        self._t0 = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)
        head = QHBoxLayout()
        ico = QLabel()
        ico.setPixmap(icons.pixmap(icon_name, 32, icons.NORMAL, self.devicePixelRatioF()))
        head.addWidget(ico)
        self.title = QLabel(title)
        self.title.setObjectName("title")
        head.addWidget(self.title, 1)
        lay.addLayout(head)

        self.stage = QLabel("Starting...")
        self.stage.setWordWrap(True)
        lay.addWidget(self.stage)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(True)
        self.bar.setFormat("%p%")
        self.bar.setMinimumHeight(22)
        lay.addWidget(self.bar)

        foot = QHBoxLayout()
        self.elapsed = QLabel("")
        self.elapsed.setObjectName("hint")
        note = QLabel("Please wait; this can't be cancelled part-way.")
        note.setObjectName("hint")
        foot.addWidget(note, 1)
        foot.addWidget(self.elapsed)
        lay.addLayout(foot)

        self._clock = QTimer(self)
        self._clock.timeout.connect(self._tick)
        self._clock.start(200)
        QTimer.singleShot(0, self._start)

    # -- lifecycle -------------------------------------------------------------------------------
    def _start(self):
        if self._ready is not None and not self._ready():
            self.stage.setText(self._waiting_text)
            self.bar.setRange(0, 0)        # indeterminate while waiting
            QTimer.singleShot(100, self._start)
            return
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self._t0 = time.monotonic()
        self._job = _Job(self._fn)
        self._job.progress.connect(self._on_progress)
        self._job.finished.connect(self._on_finished)
        self._job.start()

    def _on_progress(self, frac, label):
        self._frac = max(self._frac, min(1.0, frac))     # never move backwards
        self.bar.setValue(int(self._frac * 1000))
        if label:
            self.stage.setText(label + "...")

    def _on_finished(self):
        self._finished = True
        self._clock.stop()
        self.bar.setValue(1000)
        self.accept()

    def _tick(self):
        if self._t0 is not None:
            s = int(time.monotonic() - self._t0)
            self.elapsed.setText(f"{s // 60}:{s % 60:02d}")

    # -- not closable while running -----------------------------------------------------------------
    def reject(self):
        if self._finished:
            super().reject()

    def closeEvent(self, event):
        if self._finished:
            super().closeEvent(event)
        else:
            event.ignore()

    def run(self):
        self.exec()
        job = self._job
        if job is None:
            return None
        job.wait()
        if job.error is not None:
            raise job.error
        return job.result


def run_with_progress(parent, title, icon_name, fn, ready=None):
    dlg = ExportProgressDialog(parent, title, icon_name, fn, ready)
    try:
        return dlg.run()
    finally:
        dlg.deleteLater()
