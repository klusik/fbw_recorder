# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: src/fbw_recorder/presentation/event_models.py
# Module Type: Presentation
# Purpose: Adapt bounded recorder rows to Qt table views.
# Responsibilities: Display event and incident records with stable identities.
# Author: Rudolf Klusal
# License: GPL-3.0-only
"""Qt presentation models for timeline and incident rows."""

from collections.abc import Mapping, Sequence

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt

Row = dict[str, object]
EVENT_COLUMNS = ("UTC", "Source", "Severity", "Event", "Details")
INCIDENT_COLUMNS = ("UTC", "Type", "Description", "Session")
# Type: int; Units: rows; Scope: desktop table models.
# Consumers: EventTableModel and IncidentTableModel. Rationale: Bound memory.
MODEL_ROW_LIMIT = 5_000


class EventTableModel(QAbstractTableModel):
    """Present a bounded list of timeline event rows."""

    def __init__(self) -> None:
        """Initialize an empty event table model.

        Returns:
            None: Creates the model with no displayed events.
        """
        super().__init__()
        self._rows: list[Row] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        """Return the number of visible event rows.

        Args:
            parent (QModelIndex): Parent index, unused by this flat model.

        Returns:
            int: Visible row count.
        """
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        """Return the number of event columns.

        Args:
            parent (QModelIndex): Parent index, unused by this flat model.

        Returns:
            int: Event column count.
        """
        return 0 if parent.isValid() else len(EVENT_COLUMNS)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        """Return display values or stable event identifiers.

        Args:
            index (QModelIndex): Cell requested by the view.
            role (int): Qt data role requested by the view.

        Returns:
            object: Cell value, event identifier, or None when unavailable.
        """
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        row = self._rows[index.row()]
        if role == Qt.ItemDataRole.UserRole:
            return row.get("id")
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        values = (
            row.get("utc", ""), row.get("source", ""),
            row.get("severity", ""), row.get("kind", ""),
            row.get("payload", ""),
        )
        return str(values[index.column()])

    def headerData(self, section: int, orientation: Qt.Orientation,
                   role: int = Qt.ItemDataRole.DisplayRole) -> object:
        """Return a visible header label.

        Args:
            section (int): Header section index.
            orientation (Qt.Orientation): Horizontal or vertical orientation.
            role (int): Qt data role requested by the view.

        Returns:
            object: Header label or None when the role is unsupported.
        """
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return EVENT_COLUMNS[section]
        return section + 1

    def replace_rows(self, rows: Sequence[Mapping[str, object]]) -> None:
        """Replace visible rows while enforcing the presentation bound.

        Args:
            rows (Sequence[Mapping[str, object]]): Newest-first source page.

        Returns:
            None: Resets the model to the supplied bounded page.
        """
        self.beginResetModel()
        self._rows = [dict(row) for row in rows[-MODEL_ROW_LIMIT:]]
        self.endResetModel()


class IncidentTableModel(EventTableModel):
    """Present incident records in the same bounded table framework."""

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        """Return the number of incident columns.

        Args:
            parent (QModelIndex): Parent index, unused by this flat model.

        Returns:
            int: Incident column count.
        """
        return 0 if parent.isValid() else len(INCIDENT_COLUMNS)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        """Return incident cell values or stable incident identifiers.

        Args:
            index (QModelIndex): Cell requested by the view.
            role (int): Qt data role requested by the view.

        Returns:
            object: Cell value, incident identifier, or None when unavailable.
        """
        if not index.isValid() or index.row() >= len(self._rows):
            return None
        row = self._rows[index.row()]
        if role == Qt.ItemDataRole.UserRole:
            return row.get("id")
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        values = (row.get("utc", ""), row.get("kind", ""),
                  row.get("description", ""), row.get("session_id", ""))
        return str(values[index.column()])

    def headerData(self, section: int, orientation: Qt.Orientation,
                   role: int = Qt.ItemDataRole.DisplayRole) -> object:
        """Return an incident table header.

        Args:
            section (int): Header section index.
            orientation (Qt.Orientation): Header orientation.
            role (int): Qt data role requested by the view.

        Returns:
            object: Header label or None when the role is unsupported.
        """
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            return INCIDENT_COLUMNS[section]
        return section + 1
