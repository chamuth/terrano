"""Kept for imports: the Inspector's numeric field is now a ValueField (drag to scrub, click to type)."""
from src.ui.widgets.value_field import ValueField


class NumericSlider(ValueField):
    def __init__(self, value=0, min_val=0, max_val=100, is_float=False, parent=None):
        super().__init__(value, min_val, max_val, is_float=is_float, parent=parent)
