"""
Houdini-style numeric fields, used for every number in the editor.

ValueField: one number. Drag left / right to scrub it (Shift fine, Ctrl snaps to the step), click
without dragging to type an exact value (simple arithmetic like `2*5` or `100/3` is evaluated),
Up / Down step it. The mouse wheel never changes it: wheel events go on to the scroll area.

RangeField: a Min .. Max pair as one bar with two handles. Drag a handle to move that end, drag
the filled span to move both, click the left / right half to type that end.

Both keep QSpinBox's API where the editor uses it (value / setValue / setRange / setDecimals /
setSingleStep / setPrefix / setSuffix / setSpecialValueText, valueChanged fires from setValue when
the value changes and signals aren't blocked), plus dragStarted / dragFinished so a whole drag can
become one undo step.
"""
import ast
import math
import operator

from PyQt6.QtCore import Qt, pyqtSignal, QRectF, QEvent, QSize
from PyQt6.QtGui import QPainter, QColor, QPen, QFontMetrics
from PyQt6.QtWidgets import QWidget, QLineEdit

from src.ui import theme

DRAG_THRESHOLD = 3          # px before a press becomes a drag
FILL_MAX_SPAN = 1e5         # wider ranges (or open ones) get no fill bar and an adaptive drag rate
HEIGHT = 22

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
        ast.USub: operator.neg, ast.UAdd: operator.pos}


def evaluate(text):
    """A number or a small arithmetic expression (+ - * / // % **, parentheses). None if invalid."""
    text = (text or "").strip().replace(",", ".")
    if not text:
        return None

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) \
                and not isinstance(node.value, bool):
            return float(node.value)
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            a, b = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Pow) and abs(b) > 64:
                raise ValueError("exponent too large")
            return _OPS[type(node.op)](a, b)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        raise ValueError("unsupported")

    try:
        v = ev(ast.parse(text, mode="eval"))
    except (SyntaxError, ValueError, TypeError, ZeroDivisionError, OverflowError, RecursionError):
        return None
    return v if math.isfinite(v) else None


def format_number(v, is_float, decimals):
    if not is_float:
        return str(int(v))
    s = f"{v:.{decimals}f}"
    if "." in s:
        s = s.rstrip("0")
        if s.endswith("."):
            s += "0"
    return "0.0" if s in ("-0.0", "-0") else s


class _NumberBase(QWidget):
    """Shared range / format / inline editor plumbing."""
    dragStarted = pyqtSignal()
    dragFinished = pyqtSignal()

    def __init__(self, is_float, min_val, max_val, parent=None):
        super().__init__(parent)
        self._is_float = bool(is_float)
        self._min = min_val
        self._max = max_val
        self._decimals = 3 if is_float else 0
        self._step = None
        self._prefix = ""
        self._suffix = ""
        self._special = ""
        self._press = None
        self._dragging = False
        self._editor = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(HEIGHT)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.SizeHorCursor)

    # -- QSpinBox-compatible configuration ------------------------------------------------------
    def setRange(self, lo, hi):
        self._min, self._max = lo, hi
        self._set_clamped_all()
        self.update()

    def setMinimum(self, lo):
        self.setRange(lo, self._max)

    def setMaximum(self, hi):
        self.setRange(self._min, hi)

    def minimum(self):
        return self._min

    def maximum(self):
        return self._max

    def setDecimals(self, d):
        self._decimals = max(0, int(d))
        self.update()

    def decimals(self):
        return self._decimals

    def setSingleStep(self, s):
        self._step = float(s) if s else None

    def singleStep(self):
        if self._step:
            return self._step
        if not self._is_float:
            return 1
        span = self._span()
        if span is not None:
            return 10 ** math.floor(math.log10(max(span, 1e-9) / 100.0))
        return 0.1

    def setPrefix(self, p):
        self._prefix = p or ""
        self.update()

    def setSuffix(self, s):
        self._suffix = s or ""
        self.update()

    def setSpecialValueText(self, t):
        self._special = t or ""
        self.update()

    def setKeyboardTracking(self, _on):
        pass

    def setButtonSymbols(self, *_a):
        pass

    def setAlignment(self, *_a):
        pass

    def sizeHint(self):
        return QSize(90, HEIGHT)

    def minimumSizeHint(self):
        return QSize(40, HEIGHT)

    # -- helpers --------------------------------------------------------------------------------
    def _span(self):
        if self._min is None or self._max is None:
            return None
        span = float(self._max) - float(self._min)
        return span if 0 < span < FILL_MAX_SPAN else None

    def _clamp(self, v):
        v = float(v)
        if self._min is not None:
            v = max(float(self._min), v)
        if self._max is not None:
            v = min(float(self._max), v)
        if not self._is_float:
            return int(round(v))
        return round(v, max(self._decimals, 6))

    def _text(self, v):
        if self._special and self._min is not None and v == self._min:
            return self._special
        return f"{self._prefix}{format_number(v, self._is_float, self._decimals)}{self._suffix}"

    def _drag_rate(self, start_value):
        """Value change per pixel of horizontal mouse movement."""
        span = self._span()
        if span is not None:
            rate = span / max(self.width() - 4, 60)
        else:
            rate = max(abs(float(start_value)), 1.0) * 0.01
        return rate

    def _drag_value(self, start_value, dx, modifiers):
        rate = self._drag_rate(start_value)
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            rate *= 0.1
        v = float(start_value) + dx * rate
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            st = self.singleStep()
            v = round(v / st) * st
        return v

    def wheelEvent(self, event):
        event.ignore()   # never changes the value: the scroll area scrolls instead

    # -- inline editor --------------------------------------------------------------------------
    def _open_editor(self, rect, value, commit):
        self._close_editor()
        ed = QLineEdit(self)
        ed.setGeometry(rect.toRect() if isinstance(rect, QRectF) else rect)
        ed.setText(format_number(value, self._is_float, max(self._decimals, 6) if self._is_float else 0))
        ed.selectAll()
        ed.installEventFilter(self)
        state = {"done": False}

        def finish(accept):
            if state["done"]:
                return
            state["done"] = True
            if accept:
                v = evaluate(ed.text())
                if v is not None:
                    commit(v)
            self._close_editor()

        ed.returnPressed.connect(lambda: finish(True))
        ed.editingFinished.connect(lambda: finish(True))
        ed._finish = finish
        self._editor = ed
        ed.show()
        ed.setFocus(Qt.FocusReason.MouseFocusReason)

    def _close_editor(self):
        ed, self._editor = self._editor, None
        if ed is not None:
            ed.removeEventFilter(self)
            ed.hide()
            ed.deleteLater()
            self.update()

    def is_editing(self):
        return self._editor is not None

    def eventFilter(self, obj, event):
        if obj is self._editor and event.type() == QEvent.Type.KeyPress \
                and event.key() == Qt.Key.Key_Escape:
            obj._finish(False)
            return True
        return super().eventFilter(obj, event)

    # -- painting helpers -----------------------------------------------------------------------
    def _frame(self, p):
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(QColor(theme.ACCENT if self.hasFocus() or self._dragging else theme.BORDER), 1))
        p.setBrush(QColor(theme.BASE if self.isEnabled() else theme.WINDOW))
        p.drawRoundedRect(r, 3, 3)
        return r.adjusted(1, 1, -1, -1)

    def _fill_color(self):
        c = QColor(theme.ACCENT)
        c.setAlpha(70 if self.isEnabled() else 30)
        return c

    def _text_color(self):
        return QColor(theme.TEXT if self.isEnabled() else "#6e6e6e")

    def changeEvent(self, event):
        if event.type() == QEvent.Type.EnabledChange:
            self.update()
        super().changeEvent(event)


class ValueField(_NumberBase):
    """One number: drag to scrub, click to type, wheel ignored."""
    valueChanged = pyqtSignal(object)   # int for int fields, float for float fields

    def __init__(self, value=0, min_val=None, max_val=None, is_float=True, parent=None, decimals=None,
                 step=None):
        super().__init__(is_float, min_val, max_val, parent)
        if decimals is not None:
            self._decimals = decimals
        if step:
            self._step = float(step)
        self._value = self._clamp(value)

    # -- value ----------------------------------------------------------------------------------
    def value(self):
        return self._value

    def setValue(self, v):
        v = self._clamp(v)
        if v == self._value:
            return
        self._value = v
        self.update()
        if not self.signalsBlocked():
            self.valueChanged.emit(v)

    def _set_clamped_all(self):
        self.setValue(self._value)

    def stepBy(self, n):
        self.setValue(self._value + n * self.singleStep())

    # -- painting -------------------------------------------------------------------------------
    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        inner = self._frame(p)
        span = self._span()
        if span is not None:
            t = (float(self._value) - float(self._min)) / span
            if t > 0:
                fill = QRectF(inner.left(), inner.top(), inner.width() * min(t, 1.0), inner.height())
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(self._fill_color())
                p.drawRoundedRect(fill, 2, 2)
        if self._editor is None:
            p.setPen(self._text_color())
            p.drawText(inner.adjusted(4, 0, -4, 0), Qt.AlignmentFlag.AlignCenter, self._text(self._value))
        p.end()

    # -- mouse / keys ---------------------------------------------------------------------------
    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._editor is not None:
            return super().mousePressEvent(event)
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self._press = (event.position().x(), self._value)
        self._dragging = False
        event.accept()

    def mouseMoveEvent(self, event):
        if self._press is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        x0, v0 = self._press
        dx = event.position().x() - x0
        if not self._dragging:
            if abs(dx) < DRAG_THRESHOLD:
                return
            self._dragging = True
            self.dragStarted.emit()
        self.setValue(self._drag_value(v0, dx, event.modifiers()))

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._press is None:
            return super().mouseReleaseEvent(event)
        self._press = None
        if self._dragging:
            self._dragging = False
            self.update()
            self.dragFinished.emit()
        else:
            self.edit()
        event.accept()

    def edit(self):
        """Open the inline text editor (Enter commits, Esc cancels)."""
        self._open_editor(QRectF(self.rect()).adjusted(1, 1, -1, -1), self._value, self.setValue)

    def keyPressEvent(self, event):
        k = event.key()
        if k in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            n = 1 if k == Qt.Key.Key_Up else -1
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                n *= 10
            self.stepBy(n)
        elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_F2):
            self.edit()
        elif event.text() and (event.text().isdigit() or event.text() in "-.("):
            self.edit()
            if self._editor is not None:
                self._editor.setText(event.text())
        else:
            super().keyPressEvent(event)


class _RangeEnd:
    """One end of a RangeField with the value / setValue / blockSignals protocol of a field."""

    def __init__(self, field, index):
        self.field = field
        self.index = index

    def value(self):
        return self.field.values()[self.index]

    def setValue(self, v):
        lo, hi = self.field.values()
        self.field.setValues(v if self.index == 0 else lo, v if self.index == 1 else hi)

    def blockSignals(self, b):
        return self.field.blockSignals(b)

    def signalsBlocked(self):
        return self.field.signalsBlocked()

    def setToolTip(self, t):
        pass


class RangeField(_NumberBase):
    """A Min .. Max pair: two handles on one bar."""
    rangeChanged = pyqtSignal(object, object)
    HANDLE_PX = 7

    def __init__(self, lo=0, hi=1, min_val=None, max_val=None, is_float=True, parent=None):
        super().__init__(is_float, min_val, max_val, parent)
        self._lo = self._clamp(lo)
        self._hi = max(self._lo, self._clamp(hi))
        self._grab = None   # 0 lo, 1 hi, 2 span

    def values(self):
        return self._lo, self._hi

    def end(self, index):
        return _RangeEnd(self, index)

    def setValues(self, lo, hi):
        lo, hi = self._clamp(lo), self._clamp(hi)
        if lo > hi:
            lo, hi = (hi, hi) if self._grab == 1 else (lo, lo)
        if (lo, hi) == (self._lo, self._hi):
            return
        self._lo, self._hi = lo, hi
        self.update()
        if not self.signalsBlocked():
            self.rangeChanged.emit(lo, hi)

    def _set_clamped_all(self):
        self.setValues(self._lo, self._hi)

    # -- geometry -------------------------------------------------------------------------------
    def _inner(self):
        return QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)

    def _x_of(self, v):
        span = self._span()
        if span is None:
            return None
        r = self._inner()
        return r.left() + r.width() * (float(v) - float(self._min)) / span

    def _hit(self, x):
        xl, xh = self._x_of(self._lo), self._x_of(self._hi)
        if xl is None:
            return 0 if x < self.width() / 2 else 1
        dl, dh = abs(x - xl), abs(x - xh)
        if min(dl, dh) <= self.HANDLE_PX:
            if abs(dl - dh) < 0.5:   # handles on top of each other: pick by side
                return 0 if x < xl else 1
            return 0 if dl < dh else 1
        if xl < x < xh:
            return 2
        return 0 if dl < dh else 1

    # -- painting -------------------------------------------------------------------------------
    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        inner = self._frame(p)
        xl, xh = self._x_of(self._lo), self._x_of(self._hi)
        if xl is not None:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self._fill_color())
            p.drawRect(QRectF(xl, inner.top(), max(xh - xl, 1.0), inner.height()))
            hc = QColor(theme.ACCENT if self.isEnabled() else theme.BORDER)
            p.setBrush(hc)
            for x in (xl, xh):
                p.drawRoundedRect(QRectF(x - 1.5, inner.top() + 1, 3, inner.height() - 2), 1, 1)
        if self._editor is None:
            p.setPen(self._text_color())
            txt = inner.adjusted(6, 0, -6, 0)
            p.drawText(txt, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._text(self._lo))
            p.drawText(txt, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, self._text(self._hi))
            dim = QColor(theme.TEXT_DIM)
            p.setPen(dim)
            p.drawText(txt, Qt.AlignmentFlag.AlignCenter, "–")
        p.end()

    def sizeHint(self):
        return QSize(140, HEIGHT)

    # -- mouse ----------------------------------------------------------------------------------
    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._editor is not None:
            return super().mousePressEvent(event)
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        x = event.position().x()
        self._grab = self._hit(x)
        self._press = (x, self._lo, self._hi)
        self._dragging = False
        event.accept()

    def mouseMoveEvent(self, event):
        if self._press is None or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        x0, lo0, hi0 = self._press
        dx = event.position().x() - x0
        if not self._dragging:
            if abs(dx) < DRAG_THRESHOLD:
                return
            self._dragging = True
            self.dragStarted.emit()
        m = event.modifiers()
        if self._grab == 0:
            self.setValues(min(self._drag_value(lo0, dx, m), hi0), hi0)
        elif self._grab == 1:
            self.setValues(lo0, max(self._drag_value(hi0, dx, m), lo0))
        else:
            d = self._drag_value(lo0, dx, m) - lo0
            if self._min is not None:
                d = max(d, float(self._min) - lo0)
            if self._max is not None:
                d = min(d, float(self._max) - hi0)
            self.setValues(lo0 + d, hi0 + d)

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._press is None:
            return super().mouseReleaseEvent(event)
        x = self._press[0]
        self._press = None
        if self._dragging:
            self._dragging = False
            self._grab = None
            self.update()
            self.dragFinished.emit()
        else:
            self._grab = None
            self.edit(0 if x < self.width() / 2 else 1)
        event.accept()

    def edit(self, index):
        """Type one end: 0 = min (left half), 1 = max (right half)."""
        r = self._inner()
        half = QRectF(r.left(), r.top(), r.width() / 2, r.height())
        if index == 1:
            half.moveLeft(r.left() + r.width() / 2)
        lo, hi = self._lo, self._hi

        def commit(v):
            self._grab = index
            if index == 0:
                self.setValues(min(v, self._hi), self._hi)
            else:
                self.setValues(self._lo, max(v, self._lo))
            self._grab = None

        self._open_editor(half, lo if index == 0 else hi, commit)


class SpinBox(ValueField):
    """Drop-in for QSpinBox: an int ValueField."""

    def __init__(self, parent=None):
        super().__init__(0, 0, 99, is_float=False, parent=parent)


class DoubleSpinBox(ValueField):
    """Drop-in for QDoubleSpinBox: a float ValueField (2 decimals, 0..99 like Qt's default)."""

    def __init__(self, parent=None):
        super().__init__(0.0, 0.0, 99.99, is_float=True, parent=parent, decimals=2)
