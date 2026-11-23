"""
Curve editor for tree properties: drag points, double-click to add one, right-click to remove it,
presets. x runs 0..1 (along the parent between First and Last, or along the node), y 0..`y_max`.
"""
from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget)
from src.ui.widgets.value_field import SpinBox, DoubleSpinBox

from src.trees import curves

PAD = 14
HIT = 8


class CurveWidget(QWidget):
    changed = pyqtSignal(list)

    def __init__(self, points=None, y_max=1.0, parent=None):
        super().__init__(parent)
        self.points = curves.normalize(points) or [[0.0, 1.0], [1.0, 1.0]]
        self.y_max = y_max
        self._drag = None
        self.setMinimumSize(320, 200)
        self.setMouseTracking(True)

    # -- mapping --
    def _rect(self):
        return QRectF(PAD, PAD, self.width() - 2 * PAD, self.height() - 2 * PAD)

    def _to_px(self, p):
        r = self._rect()
        return QPointF(r.left() + p[0] * r.width(), r.bottom() - p[1] / self.y_max * r.height())

    def _from_px(self, pos):
        r = self._rect()
        x = (pos.x() - r.left()) / max(r.width(), 1)
        y = (r.bottom() - pos.y()) / max(r.height(), 1) * self.y_max
        return [min(1.0, max(0.0, x)), min(self.y_max, max(0.0, y))]

    def _hit(self, pos):
        for i, p in enumerate(self.points):
            q = self._to_px(p)
            if abs(q.x() - pos.x()) <= HIT and abs(q.y() - pos.y()) <= HIT:
                return i
        return None

    def set_points(self, points):
        self.points = curves.normalize(points) or [[0.0, 1.0], [1.0, 1.0]]
        self.update()

    # -- painting --
    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        r = self._rect()
        p.fillRect(self.rect(), pal.base())
        grid = QPen(pal.mid().color())
        grid.setWidthF(0.6)
        p.setPen(grid)
        for k in range(5):
            x = r.left() + r.width() * k / 4
            y = r.top() + r.height() * k / 4
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
        if self.y_max > 1.0:
            one = self._to_px([0, 1.0]).y()
            p.setPen(QPen(pal.highlight().color().darker(160), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(r.left(), one), QPointF(r.right(), one))
        path = QPainterPath()
        n = 80
        for i in range(n + 1):
            x = i / n
            q = self._to_px([x, float(curves.evaluate(self.points, x))])
            path.moveTo(q) if i == 0 else path.lineTo(q)
        p.setPen(QPen(pal.highlight().color(), 2))
        p.drawPath(path)
        p.setBrush(pal.text())
        p.setPen(Qt.PenStyle.NoPen)
        for i, pt in enumerate(self.points):
            q = self._to_px(pt)
            p.setBrush(QColor("#f5b041") if i == self._drag else pal.text())
            p.drawEllipse(q, 4.5, 4.5)

    # -- editing --
    def mousePressEvent(self, e):
        i = self._hit(e.position())
        if e.button() == Qt.MouseButton.RightButton:
            if i is not None and 0 < i < len(self.points) - 1:
                del self.points[i]
                self._emit()
            return
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag = i
            self.update()

    def mouseDoubleClickEvent(self, e):
        if self._hit(e.position()) is None:
            self.points.append(self._from_px(e.position()))
            self.points = curves.normalize(self.points)
            self._emit()

    def mouseMoveEvent(self, e):
        if self._drag is None:
            self.setCursor(Qt.CursorShape.PointingHandCursor if self._hit(e.position()) is not None
                           else Qt.CursorShape.ArrowCursor)
            return
        x, y = self._from_px(e.position())
        i = self._drag
        if i == 0:
            x = 0.0
        elif i == len(self.points) - 1:
            x = 1.0
        else:
            x = min(max(x, self.points[i - 1][0] + 0.01), self.points[i + 1][0] - 0.01)
        self.points[i] = [round(x, 4), round(y, 4)]
        self._emit()

    def mouseReleaseEvent(self, _e):
        self._drag = None
        self.update()

    def _emit(self):
        self.update()
        self.changed.emit([list(p) for p in self.points])


class CurveDialog(QDialog):
    """Edit one property's curve; `changed` fires live so the preview follows."""
    changed = pyqtSignal(list)

    def __init__(self, title, points, kind, base_value=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        lay = QVBoxLayout(self)
        where = ("x: position on the parent, from the generator's First to its Last boundary"
                 if kind == "parent" else "x: along the node, from its base to its tip")
        hint = QLabel(f"{where}. y multiplies the value"
                      + (f" ({base_value:g})" if isinstance(base_value, (int, float)) else "")
                      + ". Drag points; double-click adds one; right-click removes it.")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        ymax = max(1.0, max((p[1] for p in (points or [])), default=1.0))
        self.curve = CurveWidget(points, ymax)
        self.curve.changed.connect(self.changed)
        lay.addWidget(self.curve, 1)
        row = QHBoxLayout()
        row.addWidget(QLabel("Preset"))
        self.preset = QComboBox()
        self.preset.addItem("")
        self.preset.addItems(list(curves.PRESETS))
        self.preset.activated.connect(self._preset)
        row.addWidget(self.preset)
        row.addWidget(QLabel("Range"))
        self.ymax = DoubleSpinBox()
        self.ymax.setRange(1.0, 10.0)
        self.ymax.setSingleStep(0.5)
        self.ymax.setValue(ymax)
        self.ymax.valueChanged.connect(self._range)
        row.addWidget(self.ymax)
        row.addStretch()
        lay.addLayout(row)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Reset)
        bb.accepted.connect(self.accept)
        bb.button(QDialogButtonBox.StandardButton.Reset).clicked.connect(lambda: self._set(None))
        lay.addWidget(bb)
        self._reset_points = None
        self.resize(460, 360)

    def points(self):
        return [list(p) for p in self.curve.points]

    def _set(self, pts):
        self.reset_requested = pts is None
        self.curve.set_points(pts or [[0.0, 1.0], [1.0, 1.0]])
        self.changed.emit(None if pts is None else self.points())

    def _preset(self, i):
        name = self.preset.itemText(i)
        if name:
            self._set(curves.PRESETS[name])

    def _range(self, v):
        self.curve.y_max = v
        self.curve.update()
