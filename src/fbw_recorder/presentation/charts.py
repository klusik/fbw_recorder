# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/presentation/charts.py
# Module Type: Presentation
# Purpose: Render bounded telemetry series with native Qt painting.
# Responsibilities: Draw axes and sampled metric lines without extra backends.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Lightweight native chart widgets for historical and live metrics."""

from collections.abc import Sequence

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QMouseEvent, QPainter, QPainterPath, QPen, QWheelEvent
from PySide6.QtWidgets import QWidget

# Type: int; Units: points; Scope: each painted series.
# Consumers: MetricChart.set_series. Rationale: Bound repaint work.
CHART_SAMPLE_LIMIT = 1_200
# Type: float. Units: ratio. Scope: one wheel zoom increment.
# Consumers: MetricChart.wheelEvent. Rationale: Keep interactive zoom controlled.
CHART_ZOOM_FACTOR = 1.2


class MetricChart(QWidget):
    """Paint one series with native widgets and system colors."""

    viewport_changed = Signal(float, float)

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        """Create a titled metric chart.

        Args:
            title (str): Chart heading.
            parent (QWidget | None): Optional parent widget.

        Returns:
            None: Initializes the empty chart.
        """
        super().__init__(parent)
        self._title = title
        self._values: list[float] = []
        self._viewport_start = 0.0
        self._viewport_end = 1.0
        self._drag_origin: QPoint | None = None
        self.setMinimumHeight(190)

    def set_series(self, values: Sequence[float],
                   x_values: Sequence[float] | None = None) -> None:
        """Set a bounded series and schedule a repaint.

        Args:
            values (Sequence[float]): Metric values ordered by time.
            x_values (Sequence[float] | None): Optional shared time coordinates.

        Returns:
            None: Stores a bounded rendering sample.
        """
        stride = max(1, len(values) // CHART_SAMPLE_LIMIT)
        self._values = [float(value) for value in values[::stride]][-CHART_SAMPLE_LIMIT:]
        self._x_values = (
            [float(value) for value in x_values[::stride]][-CHART_SAMPLE_LIMIT:]
            if x_values is not None else list(range(len(self._values)))
        )
        self.update()

    def set_viewport(self, start: float, end: float) -> None:
        """Set a normalized visible range for synchronized series.

        Args:
            start (float): Inclusive normalized left edge from zero to one.
            end (float): Exclusive normalized right edge from zero to one.

        Returns:
            None: Updates the horizontal plot range.
        """
        width = min(1.0, max(0.01, end - start))
        self._viewport_start = min(max(0.0, start), 1.0 - width)
        self._viewport_end = self._viewport_start + width
        self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:
        """Zoom the horizontal range around the mouse cursor.

        Args:
            event (QWheelEvent): Wheel event supplied by Qt.

        Returns:
            None: Updates and publishes the synchronized viewport.
        """
        if not self._values:
            return
        factor = 1.0 / CHART_ZOOM_FACTOR if event.angleDelta().y() > 0 else CHART_ZOOM_FACTOR
        anchor_ratio = min(1.0, max(0.0, event.position().x() / max(1, self.width())))
        anchor = self._viewport_start + anchor_ratio * (
            self._viewport_end - self._viewport_start
        )
        width = min(1.0, max(0.01, (
            self._viewport_end - self._viewport_start
        ) * factor))
        start = anchor - anchor_ratio * width
        self.set_viewport(start, start + width)
        self.viewport_changed.emit(self._viewport_start, self._viewport_end)
        event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """Begin a left-button pan gesture.

        Args:
            event (QMouseEvent): Mouse event supplied by Qt.

        Returns:
            None: Stores the pointer origin.
        """
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.position().toPoint()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """Pan the chart and publish the range to sibling charts.

        Args:
            event (QMouseEvent): Mouse event supplied by Qt.

        Returns:
            None: Updates a shared normalized viewport.
        """
        if self._drag_origin is None:
            super().mouseMoveEvent(event)
            return
        position = event.position().toPoint()
        delta = position.x() - self._drag_origin.x()
        width = self._viewport_end - self._viewport_start
        shift = -delta / max(1, self.width()) * width
        self._drag_origin = position
        self.set_viewport(self._viewport_start + shift,
                          self._viewport_end + shift)
        self.viewport_changed.emit(self._viewport_start, self._viewport_end)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        """End a left-button pan gesture.

        Args:
            event (QMouseEvent): Mouse event supplied by Qt.

        Returns:
            None: Clears the drag state.
        """
        self._drag_origin = None
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: object) -> None:
        """Paint title, grid and sampled metric line.

        Args:
            event (object): Qt paint event supplied by the framework.

        Returns:
            None: Paints into the widget's current system palette.
        """
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        palette = self.palette()
        bounds = QRectF(self.rect()).adjusted(12, 12, -12, -12)
        painter.setPen(palette.color(self.foregroundRole()))
        painter.drawText(bounds.left(), bounds.top() + 16, self._title)
        plot = bounds.adjusted(0, 25, 0, 0)
        painter.setPen(QPen(palette.color(self.midRole()), 1))
        for fraction in (0.0, 0.5, 1.0):
            y = plot.top() + plot.height() * fraction
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
        if not self._values:
            painter.setPen(palette.color(self.midRole()))
            painter.drawText(plot, Qt.AlignmentFlag.AlignCenter, "No data available")
            return
        start_index = int(self._viewport_start * len(self._values))
        end_index = max(start_index + 1, int(self._viewport_end * len(self._values)))
        visible_values = self._values[start_index:end_index]
        low = min(visible_values)
        high = max(visible_values)
        spread = max(high - low, 1e-9)
        path = QPainterPath()
        for offset, value in enumerate(visible_values):
            x = plot.left() + plot.width() * offset / max(1, len(visible_values) - 1)
            y = plot.bottom() - (value - low) / spread * plot.height()
            point = QPointF(x, y)
            if offset == 0:
                path.moveTo(point)
            else:
                path.lineTo(point)
        painter.setPen(QPen(palette.color(self.highlight()), 2))
        painter.drawPath(path)
