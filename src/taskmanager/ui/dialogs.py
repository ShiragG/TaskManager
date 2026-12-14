from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date
from pathlib import Path

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QBrush, QColor, QMouseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from taskmanager.domain import (
    PRIORITY_DEFAULT,
    PRIORITY_MAX,
    PRIORITY_MIN,
    Project,
    Task,
    WORKFLOW_STATUS_LABELS,
    WorkflowStatus,
    clamp_priority,
    contrast_foreground,
    parse_workflow_status,
    priority_color_hex,
)
from taskmanager.services.settings_service import (
    DEFAULT_IMAGE_PREVIEW_WIDTH,
    Settings,
)
from taskmanager.ui.markdown_editor import MarkdownEditRow, MarkdownTextEdit

logger = logging.getLogger(__name__)

SWATCH_SIZE = 22


class ColorSwatchButton(QToolButton):
    """Palette swatch; optional right-click removal for custom colors."""

    def __init__(
        self,
        color: str,
        *,
        tooltip: str,
        removable: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.hex_color = color
        self.removable = removable
        self.setToolTip(tooltip)
        self.setFixedSize(SWATCH_SIZE, SWATCH_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        border = "#94a3b8" if color.lower() in {"#ffffff", "#fff"} else "#334155"
        self.setStyleSheet(
            f"QToolButton {{ background-color: {color}; border: 1px solid {border}; "
            f"border-radius: 3px; }}"
            f"QToolButton:hover {{ border: 2px solid #0f766e; }}"
        )
        self._on_remove = None

    def set_remove_handler(self, handler) -> None:
        self._on_remove = handler

    def mousePressEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if (
            event.button() == Qt.MouseButton.RightButton
            and self.removable
            and self._on_remove is not None
        ):
            self._on_remove()
            event.accept()
            return
        super().mousePressEvent(event)


class ProjectDialog(QDialog):
    def __init__(self, parent=None, *, name: str = "", title: str = "Проект") -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(name)
        form.addRow("Имя", self.name_edit)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, "Ошибка", "Введите имя проекта")
            return
        self.accept()

    @property
    def project_name(self) -> str:
        return self.name_edit.text().strip()


# Backward-compatible alias
DirectoryDialog = ProjectDialog


def history_browser_page(
    rows: list[dict[str, str]],
    *,
    files_dir: Path | None = None,
    image_preview_width: int = DEFAULT_IMAGE_PREVIEW_WIDTH,
) -> QWidget | None:
    """History list with a bottom-left order button. None when there are no rows.

    The button flips newest-first and oldest-first in the view only.
    Pictures use the same read-only text view as a task body: preview width,
    the on-screen size menu, and Ctrl+click. The text is not editable.
    """
    from taskmanager.domain.markdown_body import render_history_html

    if not rows:
        return None
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 4, 0, 0)
    browser = MarkdownTextEdit(None)
    browser.setReadOnly(True)
    browser.setPlaceholderText("")
    browser.image_preview_width = image_preview_width
    order = {"newest_first": True}

    def paint() -> None:
        shown = rows if order["newest_first"] else list(reversed(rows))
        browser.show_html(render_history_html(shown, files_dir=files_dir))
        button.setText("Сначала старые" if order["newest_first"] else "Сначала новые")

    def toggle() -> None:
        order["newest_first"] = not order["newest_first"]
        paint()

    layout.addWidget(browser, 1)
    row = QHBoxLayout()
    button = QPushButton()
    button.setObjectName("secondaryButton")
    button.clicked.connect(toggle)
    row.addWidget(button)
    row.addStretch()
    layout.addLayout(row)
    paint()
    return page


class TaskDialog(QDialog):
    def __init__(
        self,
        settings: Settings,
        parent=None,
        *,
        task: Task | None = None,
        title: str = "Заявка",
        allow_template: bool = True,
        create_folder_default: bool | None = None,
        folder_validator: Callable[["TaskDialog"], str | None] | None = None,
        initial_number: str = "",
        initial_description: str = "",
        initial_priority: int | None = None,
        initial_links: list[tuple[str, str]] | None = None,
        source_linked: bool = False,
        initial_source_status: str = "",
        reminder_rows: list[tuple[int, str]] | None = None,
        on_delete_reminder: Callable[[int], bool] | None = None,
        reminder_service=None,
        on_reminders_changed: Callable[[], None] | None = None,
        source_files_dir: Path | None = None,
        history_rows: list[dict[str, str]] | None = None,
        open_task: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(560)
        self._settings = settings
        self._task = task
        self._folder_validator = folder_validator
        self._open_task = open_task
        self._source_linked = bool(
            source_linked or (task is not None and task.has_source)
        )
        self._on_delete_reminder = on_delete_reminder
        self._reminder_service = reminder_service
        self._on_reminders_changed = on_reminders_changed
        self._history_files_dir = source_files_dir
        self.prepared_image_number: str | None = None

        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        main_page = QWidget()
        main_layout = QVBoxLayout(main_page)
        form = QFormLayout()

        number_value = task.number if task else initial_number
        self.number_edit = QLineEdit(number_value)
        form.addRow("Номер", self.number_edit)

        desc_value = task.description if task else initial_description
        self.description_row = MarkdownEditRow(
            title="Описание",
            markdown=desc_value,
            source_files_dir=source_files_dir,
            show_source_files_button=True,
            image_preview_width=settings.image_preview_width,
            open_task=self._open_task,
        )
        form.addRow("Описание", self.description_row)

        self.comment_row = MarkdownEditRow(
            title="Комментарий",
            markdown=task.comment if task else "",
            image_preview_width=settings.image_preview_width,
            open_task=self._open_task,
        )
        form.addRow("Комментарий", self.comment_row)

        self.priority_combo = QComboBox()
        for value in range(PRIORITY_MIN, PRIORITY_MAX + 1):
            self.priority_combo.addItem(str(value), value)
            bg = priority_color_hex(value)
            self.priority_combo.setItemData(
                value, QBrush(QColor(bg)), Qt.ItemDataRole.BackgroundRole
            )
            self.priority_combo.setItemData(
                value,
                QBrush(QColor(contrast_foreground(bg))),
                Qt.ItemDataRole.ForegroundRole,
            )
        if task:
            initial_priority_value = clamp_priority(task.priority)
        elif initial_priority is not None:
            initial_priority_value = clamp_priority(initial_priority)
        else:
            initial_priority_value = PRIORITY_DEFAULT
        self.priority_combo.setCurrentIndex(initial_priority_value)
        self.priority_combo.currentIndexChanged.connect(self._sync_priority_combo_color)
        self._sync_priority_combo_color()
        form.addRow("Приоритет", self.priority_combo)

        self.workflow_combo = QComboBox()
        for status, label in WORKFLOW_STATUS_LABELS.items():
            self.workflow_combo.addItem(label, status.value)
        self.source_status_edit = QLineEdit()
        self.source_status_edit.setReadOnly(True)
        if self._source_linked:
            if task and task.has_source:
                src_text = (
                    task.source_status_label or task.source_status_id or ""
                ).strip()
            else:
                src_text = (initial_source_status or "").strip()
            self.source_status_edit.setText(src_text)
            self.source_status_edit.setPlaceholderText("Нет данных из источника")
            form.addRow("Статус источника", self.source_status_edit)
            self.workflow_combo.setVisible(False)
        else:
            initial_wf = (
                task.workflow_status if task else WorkflowStatus.NEW
            )
            idx = self.workflow_combo.findData(initial_wf.value)
            self.workflow_combo.setCurrentIndex(idx if idx >= 0 else 0)
            form.addRow("Статус работы", self.workflow_combo)
            self.source_status_edit.setVisible(False)

        self.date_end_edit = QDateEdit()
        self.date_end_edit.setCalendarPopup(True)
        self.date_end_edit.setDisplayFormat("dd.MM.yyyy")
        self.has_date_end = QCheckBox("Указать срок")
        if task and task.date_end:
            self.has_date_end.setChecked(True)
            self.date_end_edit.setDate(
                QDate(task.date_end.year, task.date_end.month, task.date_end.day)
            )
        else:
            self.has_date_end.setChecked(False)
            self.date_end_edit.setDate(QDate.currentDate())
        self.date_end_edit.setEnabled(self.has_date_end.isChecked())
        self.has_date_end.toggled.connect(self.date_end_edit.setEnabled)
        date_row = QHBoxLayout()
        date_row.addWidget(self.has_date_end)
        date_row.addWidget(self.date_end_edit)
        form.addRow("Срок", date_row)

        self.hidden_cb = QCheckBox("Скрытая")
        self.hidden_cb.setChecked(bool(task and task.hidden))
        form.addRow(self.hidden_cb)

        folder_default = (
            settings.create_task_folder
            if create_folder_default is None
            else create_folder_default
        )
        self.create_folder_cb = QCheckBox("Создать папку на диске")
        self.create_folder_cb.setChecked(folder_default)
        self.template_cb = QCheckBox(
            f"Создать из шаблона («{settings.template_name}»)"
        )
        self.template_cb.setChecked(False)
        self.notes_cb = QCheckBox("Создать файл заметок (Notes.txt)")
        self.notes_cb.setChecked(settings.create_notes_file)

        if allow_template and task is None:
            form.addRow(self.create_folder_cb)
            form.addRow(self.template_cb)
            form.addRow(self.notes_cb)
            self.create_folder_cb.toggled.connect(self._sync_folder_options)
            self.template_cb.toggled.connect(self._on_template_toggled)
            self._sync_folder_options(self.create_folder_cb.isChecked())
        else:
            self.create_folder_cb.setVisible(False)
            self.template_cb.setVisible(False)
            self.notes_cb.setVisible(False)

        if task is not None:
            if task.created_at:
                created = QLabel(
                    task.created_at.strftime("%d.%m.%Y %H:%M:%S")
                )
                form.addRow("Создана", created)
            folder_state = (
                "есть (флаг)"
                if task.has_folder
                else "нет (только БД)"
            )
            hint = QLabel(
                f"Папка на диске: {task.folder_name} — {folder_state}"
            )
            hint.setWordWrap(True)
            hint.setStyleSheet("color: #64748b;")
            form.addRow(hint)

        main_layout.addLayout(form)

        main_layout.addWidget(QLabel("Ссылки"))
        self.links_table = QTableWidget(0, 2)
        self.links_table.setHorizontalHeaderLabels(["Имя", "URL / путь"])
        self.links_table.horizontalHeader().setStretchLastSection(True)
        self.links_table.setMinimumHeight(120)
        if task and task.links:
            for link in task.links:
                self._add_link_row(link.name, link.target)
        elif initial_links:
            for name, target in initial_links:
                self._add_link_row(name, target)
        main_layout.addWidget(self.links_table)

        link_btns = QHBoxLayout()
        add_link = QPushButton("Добавить ссылку")
        add_link.setObjectName("secondaryButton")
        add_link.clicked.connect(lambda: self._add_link_row("", ""))
        remove_link = QPushButton("Удалить ссылку")
        remove_link.setObjectName("secondaryButton")
        remove_link.clicked.connect(self._remove_link_row)
        link_btns.addWidget(add_link)
        link_btns.addWidget(remove_link)
        link_btns.addStretch()
        main_layout.addLayout(link_btns)

        self.reminders_list = QListWidget()
        self.add_reminder_btn = QPushButton("Добавить событие")
        self.add_reminder_btn.setObjectName("secondaryButton")
        self.delete_reminder_btn = QPushButton("Удалить событие")
        self.delete_reminder_btn.setObjectName("secondaryButton")
        if reminder_rows is not None:
            main_layout.addWidget(QLabel("События"))
            self.reminders_list.setMinimumHeight(80)
            for rid, label in reminder_rows:
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, rid)
                self.reminders_list.addItem(item)
            main_layout.addWidget(self.reminders_list)
            rem_btns = QHBoxLayout()
            self.add_reminder_btn.clicked.connect(self._add_reminder)
            self.delete_reminder_btn.clicked.connect(self._delete_selected_reminder)
            self.reminders_list.itemDoubleClicked.connect(self._edit_reminder)
            rem_btns.addWidget(self.add_reminder_btn)
            rem_btns.addWidget(self.delete_reminder_btn)
            rem_btns.addStretch()
            main_layout.addLayout(rem_btns)
        else:
            self.reminders_list.hide()
            self.add_reminder_btn.hide()
            self.delete_reminder_btn.hide()

        self.tabs.addTab(main_page, "Основное")
        if self._source_linked:
            self.tabs.addTab(self._build_history_page(history_rows), "История")
        layout.addWidget(self.tabs, stretch=1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _build_history_page(self, history_rows: list[dict[str, str]] | None) -> QWidget:
        """Read-only «История» tab for source-linked tasks."""
        rows = history_rows or []
        page = history_browser_page(
            rows,
            files_dir=self._history_files_dir,
            image_preview_width=self._settings.image_preview_width,
        )
        if page is not None:
            return page
        empty = QWidget()
        layout = QVBoxLayout(empty)
        hint = QLabel("История пуста. Обновите заявку из источника.")
        hint.setStyleSheet("color: #64748b;")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch()
        return empty

    def _on_template_toggled(self, checked: bool) -> None:
        if checked:
            self.create_folder_cb.setChecked(True)
        self._sync_folder_options(self.create_folder_cb.isChecked())

    def _sync_folder_options(self, has_folder: bool) -> None:
        self.template_cb.setEnabled(has_folder)
        self.notes_cb.setEnabled(has_folder)
        if not has_folder:
            self.template_cb.setChecked(False)
            self.notes_cb.setChecked(False)

    def _sync_priority_combo_color(self) -> None:
        color = priority_color_hex(self.priority)
        fg = contrast_foreground(color)
        self.priority_combo.setStyleSheet(
            f"QComboBox {{ background-color: {color}; color: {fg}; }}"
        )

    def _add_link_row(self, name: str, target: str) -> None:
        row = self.links_table.rowCount()
        self.links_table.insertRow(row)
        self.links_table.setItem(row, 0, QTableWidgetItem(name))
        self.links_table.setItem(row, 1, QTableWidgetItem(target))

    def _remove_link_row(self) -> None:
        row = self.links_table.currentRow()
        if row >= 0:
            self.links_table.removeRow(row)

    def _append_reminder_row(self, reminder_id: int, label: str) -> None:
        item = QListWidgetItem(label)
        item.setData(Qt.ItemDataRole.UserRole, reminder_id)
        self.reminders_list.addItem(item)

    def _add_reminder(self) -> None:
        if self._task is None or self._task.id is None or self._reminder_service is None:
            return
        from taskmanager.services.task_service import ServiceError
        from taskmanager.ui.reminders_window import (
            ReminderEditDialog,
            format_reminder_series,
        )

        edit = ReminderEditDialog(self._reminder_service, self, task=self._task)
        if edit.exec() != ReminderEditDialog.DialogCode.Accepted:
            return
        try:
            series = edit.save_to_service()
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        if series.id is None:
            return
        self._append_reminder_row(series.id, format_reminder_series(series))
        if self._on_reminders_changed is not None:
            self._on_reminders_changed()

    def _edit_reminder(self, item: QListWidgetItem) -> None:
        if self._reminder_service is None:
            return
        rid = item.data(Qt.ItemDataRole.UserRole)
        if rid is None:
            return
        from taskmanager.services.task_service import ServiceError
        from taskmanager.ui.reminders_window import (
            ReminderEditDialog,
            format_reminder_series,
        )

        try:
            series = self._reminder_service.get_reminder(int(rid))
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        edit = ReminderEditDialog(
            self._reminder_service, self, task=self._task, series=series
        )
        if edit.exec() != ReminderEditDialog.DialogCode.Accepted:
            return
        try:
            updated = edit.save_to_service()
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        if self._task is not None and updated.task_id != self._task.id:
            self.reminders_list.takeItem(self.reminders_list.row(item))
        else:
            item.setText(format_reminder_series(updated))
        if self._on_reminders_changed is not None:
            self._on_reminders_changed()

    def _delete_selected_reminder(self) -> None:
        item = self.reminders_list.currentItem()
        if item is None or self._on_delete_reminder is None:
            return
        rid = item.data(Qt.ItemDataRole.UserRole)
        if rid is None:
            return
        answer = QMessageBox.question(self, "Удаление", "Удалить событие?")
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self._on_delete_reminder(int(rid)):
            self.reminders_list.takeItem(self.reminders_list.row(item))

    def _accept(self) -> None:
        if not self.number_edit.text().strip():
            QMessageBox.warning(self, "Ошибка", "Введите номер заявки")
            return
        if self._folder_validator is not None:
            error = self._folder_validator(self)
            if error:
                QMessageBox.warning(self, "Ошибка", error)
                return
        self.accept()

    @property
    def number(self) -> str:
        return self.number_edit.text().strip()

    def set_images_dir_provider(
        self,
        ensure: Callable[[], Path],
        locate: Callable[[], Path | None] | None = None,
    ) -> None:
        for row in (self.description_row, self.comment_row):
            row.ensure_images_dir = ensure
            row.locate_images_dir = locate

    @property
    def description(self) -> str:
        return self.description_row.markdown

    @property
    def comment(self) -> str:
        return self.comment_row.markdown

    @property
    def priority(self) -> int:
        return clamp_priority(self.priority_combo.currentData())

    @property
    def workflow_status(self) -> WorkflowStatus:
        if self._source_linked:
            if self._task is not None:
                return self._task.workflow_status
            return WorkflowStatus.NEW
        return parse_workflow_status(self.workflow_combo.currentData())

    @property
    def date_end(self) -> date | None:
        if not self.has_date_end.isChecked():
            return None
        qd = self.date_end_edit.date()
        return date(qd.year(), qd.month(), qd.day())

    @property
    def hidden(self) -> bool:
        return self.hidden_cb.isChecked()

    @property
    def by_template(self) -> bool:
        return self.template_cb.isChecked()

    @property
    def create_notes_file(self) -> bool:
        return self.notes_cb.isChecked()

    @property
    def create_folder(self) -> bool:
        if self._task is not None:
            return self._task.has_folder
        return self.create_folder_cb.isChecked()

    @property
    def links(self) -> list[tuple[str, str]]:
        result: list[tuple[str, str]] = []
        for row in range(self.links_table.rowCount()):
            name_item = self.links_table.item(row, 0)
            target_item = self.links_table.item(row, 1)
            name = name_item.text().strip() if name_item else ""
            target = target_item.text().strip() if target_item else ""
            if name and target:
                result.append((name, target))
        return result


class MissingFoldersDialog(QDialog):
    """Startup warning listing missing folders with recreate / clear actions."""

    def __init__(
        self,
        missing: list[tuple[Project, Task]],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Папки не найдены")
        self.setMinimumWidth(480)
        self._missing = list(missing)
        self.recreate_ids: list[int] = []
        self.clear_ids: list[int] = []

        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                "У заявок с флагом папки отсутствуют каталоги на диске.\n"
                "Выберите действие для каждой или для всех:"
            )
        )
        self.list_widget = QListWidget()
        for project, task in missing:
            item = QListWidgetItem(
                f"{project.name} / {task.number} ({task.folder_name})"
            )
            item.setData(Qt.ItemDataRole.UserRole, task.id)
            self.list_widget.addItem(item)
        layout.addWidget(self.list_widget)

        row = QHBoxLayout()
        recreate_sel = QPushButton("Создать заново")
        recreate_sel.setObjectName("secondaryButton")
        recreate_sel.clicked.connect(self._recreate_selected)
        clear_sel = QPushButton("Считать без папки")
        clear_sel.setObjectName("secondaryButton")
        clear_sel.clicked.connect(self._clear_selected)
        recreate_all = QPushButton("Создать все")
        recreate_all.clicked.connect(self._recreate_all)
        clear_all = QPushButton("Все без папки")
        clear_all.setObjectName("secondaryButton")
        clear_all.clicked.connect(self._clear_all)
        row.addWidget(recreate_sel)
        row.addWidget(clear_sel)
        row.addWidget(recreate_all)
        row.addWidget(clear_all)
        layout.addLayout(row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        close_btn = buttons.button(QDialogButtonBox.StandardButton.Close)
        if close_btn:
            close_btn.clicked.connect(self.accept)
        layout.addWidget(buttons)

    def _selected_ids(self) -> list[int]:
        ids: list[int] = []
        for item in self.list_widget.selectedItems():
            value = item.data(Qt.ItemDataRole.UserRole)
            if value is not None:
                ids.append(int(value))
        return ids

    def _all_ids(self) -> list[int]:
        ids: list[int] = []
        for i in range(self.list_widget.count()):
            value = self.list_widget.item(i).data(Qt.ItemDataRole.UserRole)
            if value is not None:
                ids.append(int(value))
        return ids

    def _recreate_selected(self) -> None:
        ids = self._selected_ids() or self._all_ids()
        self.recreate_ids = ids
        self.clear_ids = []
        self.accept()

    def _clear_selected(self) -> None:
        ids = self._selected_ids() or self._all_ids()
        self.clear_ids = ids
        self.recreate_ids = []
        self.accept()

    def _recreate_all(self) -> None:
        self.recreate_ids = self._all_ids()
        self.clear_ids = []
        self.accept()

    def _clear_all(self) -> None:
        self.clear_ids = self._all_ids()
        self.recreate_ids = []
        self.accept()


class ExcelExportDialog(QDialog):
    def __init__(
        self,
        projects: list[Project],
        parent=None,
        *,
        archive_months_by_project: dict[int, list[str]] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Экспорт в Excel")
        # ~50% larger than previous 400×(implicit ~300)
        self.setMinimumWidth(600)
        self.resize(600, 450)
        self._archive_months_by_project = archive_months_by_project or {}
        self._project_items: dict[int, QTreeWidgetItem] = {}
        self._month_items: dict[int, list[QTreeWidgetItem]] = {}

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Проекты:"))
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(True)
        for project in projects:
            if project.id is None:
                continue
            pid = int(project.id)
            project_item = QTreeWidgetItem([project.name])
            project_item.setFlags(
                project_item.flags() | Qt.ItemFlag.ItemIsUserCheckable
            )
            project_item.setCheckState(0, Qt.CheckState.Checked)
            project_item.setData(0, Qt.ItemDataRole.UserRole, ("project", pid))
            self.tree.addTopLevelItem(project_item)
            self._project_items[pid] = project_item
            month_items: list[QTreeWidgetItem] = []
            for month in self._archive_months_by_project.get(pid, []):
                month_item = QTreeWidgetItem([month])
                month_item.setFlags(
                    month_item.flags() | Qt.ItemFlag.ItemIsUserCheckable
                )
                month_item.setCheckState(0, Qt.CheckState.Checked)
                month_item.setData(0, Qt.ItemDataRole.UserRole, ("month", pid, month))
                project_item.addChild(month_item)
                month_items.append(month_item)
            self._month_items[pid] = month_items
            # Months visible only when archive is enabled
            for child in month_items:
                child.setHidden(True)
        layout.addWidget(self.tree)

        self.hidden_cb = QCheckBox("Включить скрытые")
        self.archive_cb = QCheckBox("Включить архив")
        self.archive_cb.toggled.connect(self._on_archive_toggled)
        layout.addWidget(self.hidden_cb)
        layout.addWidget(self.archive_cb)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _on_archive_toggled(self, checked: bool) -> None:
        for month_items in self._month_items.values():
            for child in month_items:
                child.setHidden(not checked)
            if checked and month_items:
                parent = month_items[0].parent()
                if parent is not None:
                    parent.setExpanded(True)

    def _accept(self) -> None:
        if not self.selected_project_ids:
            QMessageBox.warning(self, "Ошибка", "Выберите хотя бы один проект")
            return
        self.accept()

    @property
    def selected_project_ids(self) -> list[int]:
        ids: list[int] = []
        for pid, item in self._project_items.items():
            if item.checkState(0) == Qt.CheckState.Checked:
                ids.append(pid)
        return ids

    @property
    def include_hidden(self) -> bool:
        return self.hidden_cb.isChecked()

    @property
    def include_archived(self) -> bool:
        return self.archive_cb.isChecked()

    @property
    def selected_archive_months(self) -> dict[int, list[str]]:
        """project_id → selected YYYY_MM months (only when archive enabled)."""
        if not self.include_archived:
            return {}
        result: dict[int, list[str]] = {}
        for pid in self.selected_project_ids:
            month_items = self._month_items.get(pid, [])
            result[pid] = [
                item.text(0)
                for item in month_items
                if item.checkState(0) == Qt.CheckState.Checked
            ]
        return result


def source_refresh_confirm_phrases(*, keep_priority: bool) -> tuple[str, str]:
    """Overwrite fields + preserved-note for single and bulk Refresh confirms."""
    if keep_priority:
        return (
            "описание и служебные ссылки",
            "Комментарий и приоритет не изменятся.",
        )
    return (
        "описание, приоритет и служебные ссылки",
        "Комментарий не изменится.",
    )


class BulkRefreshConfirmDialog(QDialog):
    """Consent for bulk Refresh from source, with optional source-file download."""

    def __init__(
        self, count: int, parent=None, *, keep_priority: bool = False
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Обновить из источника")
        layout = QVBoxLayout(self)
        fields, note = source_refresh_confirm_phrases(keep_priority=keep_priority)
        overwrite = fields[:1].upper() + fields[1:]
        label = QLabel(
            f"Будет обновлено {count} заявок из источника. "
            f"{overwrite} перезапишутся. "
            f"{note}"
        )
        label.setWordWrap(True)
        layout.addWidget(label)
        self.download_cb = QCheckBox("Скачать файлы источника")
        self.download_cb.setChecked(True)
        layout.addWidget(self.download_cb)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @property
    def download_files(self) -> bool:
        return self.download_cb.isChecked()