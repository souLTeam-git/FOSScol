"""Results table with live updates during a run."""

from __future__ import annotations

import copy
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QApplication,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from core.specs_columns import order_dynamic_columns
from ui.dialogs import ValuePreviewDialog
from ui.widgets import SectionHeader

INTERNAL_PREFIX = "__"
TOOLTIP_LIMIT = 1500
BATCH_INTERVAL_MS = 100
BATCH_ROW_LIMIT = 50


def _plain_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple, set)):
        return str(value)
    return str(value)


def _display_value(value: Any) -> str:
    text = _plain_value(value)
    if not text:
        return ""
    text = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("\t", " ")
    if len(text) > 500:
        text = text[:500] + "…"
    return text


def _tooltip_text(text: str) -> str:
    if len(text) <= TOOLTIP_LIMIT:
        return text
    return text[: TOOLTIP_LIMIT - 1] + "…"


class _ResultsTableModel(QAbstractTableModel):
    """Virtual table model backed directly by ``list[dict[str, Any]]``.

    Avoids allocating per-cell ``QTableWidgetItem`` objects (especially for
    sparse/empty specification columns) so large crawls stay fast and light.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[dict[str, Any]] = []
        self._headers: list[str] = []
        self._error_brush = QBrush(QColor("#b42318"))
        self._ok_brush = QBrush(QColor("#1a7f37"))
        self._error_bg_brush = QBrush(QColor("#fff0f0"))
        self._bold_font = QFont()
        self._bold_font.setBold(True)

    @property
    def rows(self) -> list[dict[str, Any]]:
        return self._rows

    @property
    def headers(self) -> list[str]:
        return self._headers

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid():
            return 0
        return len(self._headers)

    def headerData(  # noqa: N802
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if role == Qt.ItemDataRole.TextAlignmentRole and orientation == Qt.Orientation.Vertical:
            return int(Qt.AlignmentFlag.AlignCenter)
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal:
            if 0 <= section < len(self._headers):
                return self._headers[section]
            return None
        return section + 1

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row_idx = index.row()
        col_idx = index.column()
        if not (0 <= row_idx < len(self._rows)) or not (0 <= col_idx < len(self._headers)):
            return None

        row = self._rows[row_idx]
        header = self._headers[col_idx]
        is_status = header == "Статус"
        status = str(row.get("__status__", ""))
        is_error = status.lower().startswith("ошибка")

        if role == Qt.ItemDataRole.DisplayRole:
            value = status if is_status else row.get(header, "")
            return _display_value(value)

        if role == Qt.ItemDataRole.ToolTipRole:
            value = status if is_status else row.get(header, "")
            plain = _plain_value(value)
            return _tooltip_text(plain) if plain else None

        if role == Qt.ItemDataRole.ForegroundRole and is_status:
            return self._error_brush if is_error else self._ok_brush

        if role == Qt.ItemDataRole.FontRole and is_status and is_error:
            return self._bold_font

        if role == Qt.ItemDataRole.BackgroundRole and is_error:
            return self._error_bg_brush

        return None

    def reset_headers(self, headers: list[str]) -> None:
        self.beginResetModel()
        self._rows = []
        self._headers = list(headers)
        self.endResetModel()

    def clear_rows(self) -> None:
        if not self._rows:
            return
        self.beginResetModel()
        self._rows = []
        self.endResetModel()

    def insert_column(self, index: int, header: str) -> None:
        self.beginInsertColumns(QModelIndex(), index, index)
        self._headers.insert(index, header)
        self.endInsertColumns()

    def append_row(self, row: dict[str, Any]) -> None:
        pos = len(self._rows)
        self.beginInsertRows(QModelIndex(), pos, pos)
        self._rows.append(dict(row))
        self.endInsertRows()


class ResultsTab(QWidget):
    count_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._column_index: dict[str, int] = {}
        self._priority_columns: Any = []
        self._running = False
        self._error_count = 0
        self._rows_since_update = 0
        self._update_timer = QTimer(self)
        self._update_timer.setSingleShot(True)
        self._update_timer.setInterval(BATCH_INTERVAL_MS)
        self._update_timer.timeout.connect(self.flush_updates)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        layout.addWidget(
            SectionHeader(
                "Результаты",
                "Строки добавляются по мере обработки страниц. Двойной щелчок открывает полное значение.",
            )
        )

        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        self.count_label = QLabel("0 строк")
        self.count_label.setObjectName("statusStrong")
        toolbar.addWidget(self.count_label)
        self.error_label = QLabel("")
        self.error_label.setObjectName("mutedLabel")
        toolbar.addWidget(self.error_label)
        toolbar.addStretch(1)

        self.copy_button = QPushButton("Копировать")
        self.copy_button.setProperty("variant", "flat")
        self.copy_button.clicked.connect(self.copy_all)
        toolbar.addWidget(self.copy_button)

        self.clear_button = QPushButton("Очистить")
        self.clear_button.setProperty("variant", "flat")
        self.clear_button.clicked.connect(self.clear_results)
        toolbar.addWidget(self.clear_button)
        layout.addLayout(toolbar)

        self._model = _ResultsTableModel(self)
        self.table = QTableView()
        self.table.setModel(self._model)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setSortingEnabled(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        vheader = self.table.verticalHeader()
        vheader.setDefaultSectionSize(30)
        vheader.setMinimumWidth(26)
        vheader.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        vheader.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        corner_btn = self.table.findChild(QAbstractButton)
        if corner_btn is not None:
            corner_layout = QVBoxLayout(corner_btn)
            corner_layout.setContentsMargins(0, 0, 0, 0)
            corner_label = QLabel("№", corner_btn)
            corner_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            corner_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            corner_label.setStyleSheet(
                "color: #4d5663; font-weight: 600; font-size: 8.5pt; background: transparent;"
            )
            corner_layout.addWidget(corner_label)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setMinimumSectionSize(80)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.doubleClicked.connect(self._on_double_clicked)
        layout.addWidget(self.table, 1)

    # ------------------------------------------------------------------
    def set_column_priority(self, priority: Any) -> None:
        """Set priority spec columns used when new columns appear."""

        self._priority_columns = copy.deepcopy(priority) if priority else []

    def prepare(self, field_names: list[str]) -> None:
        self._update_timer.stop()
        self._error_count = 0
        self._rows_since_update = 0
        headers = list(
            dict.fromkeys(
                str(name).strip()
                for name in field_names
                if str(name).strip() and not str(name).startswith(INTERNAL_PREFIX)
            )
        )
        if "Статус" not in headers:
            headers.append("Статус")
        self._model.reset_headers(headers)
        self._refresh_column_index()
        for column, header in enumerate(headers):
            width = 120 if header == "Статус" else max(130, min(260, len(header) * 9 + 30))
            self.table.setColumnWidth(column, width)
        self._update_count()
        self.count_changed.emit(0)

    @property
    def rows(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._model.rows]

    def row_count(self) -> int:
        return len(self._model.rows)

    def all_rows(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._model.rows]

    @property
    def headers(self) -> list[str]:
        return list(self._model.headers)

    def set_running(self, running: bool) -> None:
        self._running = running
        self.clear_button.setEnabled(not running)
        if not running:
            self.flush_updates()

    # ------------------------------------------------------------------
    def add_row(self, row: dict[str, Any]) -> None:
        if not self._model.headers:
            keys = [
                str(key)
                for key in row
                if not str(key).startswith(INTERNAL_PREFIX)
            ]
            keys = order_dynamic_columns(keys, self._priority_columns)
            self.prepare(keys)

        new_keys = [
            str(key)
            for key in row
            if not str(key).startswith(INTERNAL_PREFIX)
            and key not in self._column_index
        ]
        scrollbar = self.table.verticalScrollBar()
        at_bottom = scrollbar.value() >= scrollbar.maximum() - 6
        status = str(row.get("__status__", ""))
        error = status.lower().startswith("ошибка")

        for key in order_dynamic_columns(new_keys, self._priority_columns):
            if key not in self._column_index:
                self._insert_column(key)

        self._model.append_row(row)
        if error:
            self._error_count += 1
        if at_bottom:
            self.table.scrollToBottom()
        self._rows_since_update += 1
        if self._rows_since_update >= BATCH_ROW_LIMIT:
            self.flush_updates()
        elif not self._update_timer.isActive():
            self._update_timer.start()

    def _insert_column(self, header: str) -> None:
        status_index = self._column_index.get("Статус", len(self._model.headers))
        insert_at = status_index if status_index >= 0 else len(self._model.headers)
        self._model.insert_column(insert_at, header)
        self.table.setColumnWidth(insert_at, max(120, min(230, len(header) * 8 + 26)))
        self._refresh_column_index()

    def _refresh_column_index(self) -> None:
        self._column_index = {name: index for index, name in enumerate(self._model.headers)}

    def flush_updates(self) -> None:
        """Apply the batched row counter/status changes immediately."""

        if self._update_timer.isActive():
            self._update_timer.stop()
        if not self._rows_since_update:
            return
        self._rows_since_update = 0
        self._update_count()
        self.count_changed.emit(len(self._model.rows))

    def _update_count(self) -> None:
        count = len(self._model.rows)
        self.count_label.setText(f"{count} {self._plural(count, 'строка', 'строки', 'строк')}")
        self.error_label.setText(
            f"· ошибок: {self._error_count}" if self._error_count else ""
        )

    @staticmethod
    def _plural(number: int, one: str, few: str, many: str) -> str:
        if number % 10 == 1 and number % 100 != 11:
            return one
        if number % 10 in {2, 3, 4} and number % 100 not in {12, 13, 14}:
            return few
        return many

    def clear_results(self) -> None:
        if not self._model.rows:
            return
        answer = QMessageBox.question(
            self,
            "Очистить результаты",
            f"Удалить все строки результатов ({len(self._model.rows)})?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.clear_silently()

    def clear_silently(self) -> None:
        self._update_timer.stop()
        self._error_count = 0
        self._rows_since_update = 0
        self._model.clear_rows()
        self._update_count()
        self.count_changed.emit(0)

    # ------------------------------------------------------------------
    def copy_all(self) -> None:
        rows = self._model.rows
        headers = self._model.headers
        if not rows:
            return
        lines = ["\t".join(headers)]
        for row in rows:
            values = []
            for header in headers:
                value = row.get("__status__", "") if header == "Статус" else row.get(header, "")
                values.append(_plain_value(value).replace("\t", " ").replace("\n", " "))
            lines.append("\t".join(values))
        QApplication.clipboard().setText("\n".join(lines))

    def copy_selection(self) -> None:
        indexes = self.table.selectedIndexes()
        if not indexes:
            self.copy_all()
            return
        rows = sorted({index.row() for index in indexes})
        columns = sorted({index.column() for index in indexes})
        lines = []
        for row_idx in rows:
            values = []
            for col_idx in columns:
                text = self._model.data(
                    self._model.index(row_idx, col_idx), Qt.ItemDataRole.DisplayRole
                )
                values.append(str(text or "").replace("\t", " "))
            lines.append("\t".join(values))
        QApplication.clipboard().setText("\n".join(lines))

    def _on_double_clicked(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        row_index = index.row()
        rows = self._model.rows
        headers = self._model.headers
        if not (0 <= row_index < len(rows)):
            return
        row = rows[row_index]
        header = headers[index.column()] if index.column() < len(headers) else ""
        value = row.get("__status__", "") if header == "Статус" else row.get(header, "")
        dialog = ValuePreviewDialog(header, _plain_value(value), self)
        dialog.exec()

    def _show_context_menu(self, position: Any) -> None:
        index = self.table.indexAt(position)
        menu = QMenu(self)
        copy_action = menu.addAction("Копировать выделенное")
        copy_all_action = menu.addAction("Копировать всё")
        if index.isValid():
            menu.addSeparator()
            preview_action = menu.addAction("Показать полностью")
            url_action = menu.addAction("Открыть URL строки")
        else:
            preview_action = None
            url_action = None
        chosen = menu.exec(self.table.viewport().mapToGlobal(position))
        if chosen == copy_action:
            self.copy_selection()
        elif chosen == copy_all_action:
            self.copy_all()
        elif preview_action is not None and chosen == preview_action:
            self._on_double_clicked(index)
        elif url_action is not None and chosen == url_action:
            self._open_row_url(index.row())

    def _open_row_url(self, row_index: int) -> None:
        rows = self._model.rows
        if not (0 <= row_index < len(rows)):
            return
        row = rows[row_index]
        url = str(row.get("URL") or row.get("__url__") or "").strip()
        if url:
            QDesktopServices.openUrl(QUrl(url))
