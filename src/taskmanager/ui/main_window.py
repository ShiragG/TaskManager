from __future__ import annotations

import logging
import os
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QModelIndex, QItemSelectionModel, Qt, QThread, QTimer
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QIcon,
    QImage,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPalette,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QMenu,
    QProgressBar,
    QPushButton,
    QSystemTrayIcon,
    QTabBar,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from taskmanager.domain import (
    PRIORITY_DEFAULT,
    PRIORITY_MAX,
    PRIORITY_MIN,
    WORKFLOW_STATUS_LABELS,
    Project,
    Task,
    WorkflowStatus,
    clamp_priority,
    contrast_foreground,
    is_deadline_warning,
    make_folder_name,
    natural_sort_key,
    priority_color_hex,
    truncate_plain,
)
from taskmanager.domain.markdown_body import preview_html
from taskmanager.infrastructure.filesystem import (
    existing_source_file_names,
    source_files_dir,
)
from taskmanager.infrastructure.logging_setup import setup_logging
from taskmanager.infrastructure.platform_open import (
    NoDefaultProgramError,
    PlatformOpenError,
    open_file,
    open_target,
    open_with_program,
)
from taskmanager.services.excel_export import ExcelExportError, export_tasks_to_excel
from taskmanager.services.hotkeys import normalize_hotkeys
from taskmanager.services.settings_service import (
    BASE_COLOR_NAMES,
    PROJECT_DISPLAY_DROPDOWN,
    Settings,
    SettingsStore,
    source_status_mark_color,
    workflow_status_mark_color,
)
from taskmanager.services.inline_images import (
    IMAGES_DIR_NAME,
    apply_markdown_images_for_task,
)
from taskmanager.services.task_service import (
    CreateTaskRequest,
    ServiceError,
    TaskService,
    UpdateTaskRequest,
)
from taskmanager.services.update_service import (
    LatestRelease,
    UpdateService,
    asset_name_for_platform,
    current_executable,
    is_frozen,
    launch_restart_helper,
    staged_update_path,
    write_restart_helper,
)
from taskmanager.ui.dialogs import (
    BulkRefreshConfirmDialog,
    ColorSwatchButton,
    ExcelExportDialog,
    MissingFoldersDialog,
    ProjectDialog,
    SWATCH_SIZE,
    TaskDialog,
    history_browser_page,
)
from taskmanager.ui.markdown_editor import MarkdownEditDialog, MarkdownEditor
from taskmanager.infrastructure.event_sounds import event_ping_path
from taskmanager.ui.event_sound_player import EventSoundPlayer
from taskmanager.ui.reminders_window import (
    ReminderEditDialog,
    ReminderNotifyDialog,
    RemindersWindow,
    event_popup_html,
    event_text_plain,
    format_reminder_series,
)
from taskmanager.ui.settings_dialog import SettingsDialog
from taskmanager.ui.stylesheet import apply_stylesheet
from taskmanager.ui.update_worker import (
    ModuleUpdateCheckWorker,
    ModuleUpdateDownloadWorker,
    ModuleUpdateOffer,
    UpdateCheckWorker,
    UpdateDownloadWorker,
)
from taskmanager.version import get_version

logger = logging.getLogger(__name__)

TASK_ID_ROLE = Qt.ItemDataRole.UserRole
SORT_ROLE = Qt.ItemDataRole.UserRole + 1

COL_PRIORITY = 0
COL_NUMBER = 1
COL_STATUS = 2
COL_DATE = 3
COL_DESCRIPTION = 4
COL_COMMENT = 5

_SORT_COLUMN_KEYS = {
    COL_PRIORITY: "priority",
    COL_NUMBER: "number",
    COL_STATUS: "status",
    COL_DATE: "date",
    COL_DESCRIPTION: "description",
    COL_COMMENT: "comment",
}
_SORT_KEY_COLUMNS = {name: index for index, name in _SORT_COLUMN_KEYS.items()}

DESC_COL_WIDTH = 720
MSG_SELECT_ONE = "Выберите одну заявку"
STATUS_RESULT_MS = 5000


def _sort_indicator(project: Project | None) -> tuple[int, Qt.SortOrder]:
    column = project.table_sort_column if project is not None else "number"
    direction = project.table_sort_direction if project is not None else "asc"
    section = _SORT_KEY_COLUMNS.get(column, COL_NUMBER)
    order = (
        Qt.SortOrder.DescendingOrder
        if direction == "desc"
        else Qt.SortOrder.AscendingOrder
    )
    return section, order


def _format_bytes(n: int) -> str:
    value = float(n)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if value < 1024 or unit == "ГБ":
            if unit == "Б":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{n} Б"


def _format_speed(bps: float) -> str:
    return f"{_format_bytes(int(bps))}/с"


def status_mark_icon(hex_color: str) -> QIcon:
    """Small circle drawn to the left of a status label."""
    color = QColor(hex_color)
    if not color.isValid():
        return QIcon()
    size = 16
    diameter = 10
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        offset = (size - diameter) // 2
        painter.drawEllipse(offset, offset, diameter, diameter)
    finally:
        painter.end()
    return QIcon(QPixmap.fromImage(image))


class SortableItem(QTableWidgetItem):
    """Compare by SORT_ROLE so dates and numbers sort correctly."""

    def __lt__(self, other: QTableWidgetItem) -> bool:  # type: ignore[override]
        left = self.data(SORT_ROLE)
        right = other.data(SORT_ROLE)
        if left is not None and right is not None:
            return left < right
        return super().__lt__(other)


def _source_module_label(loaded) -> str:
    """Name shown when the user picks which source module to search."""
    name = (getattr(loaded.config, "display_name", "") or "").strip()
    return name or loaded.config.module_id


def _first_number_token(text: str) -> str:
    """First whitespace token of selected text, stripped of punctuation/№."""
    tokens = text.split()
    if not tokens:
        return ""
    token = tokens[0].strip("«»\"'()[]{}.,;:！？!? ")
    while token and token[0] in "№#":
        token = token[1:].lstrip()
    return token.strip()


def _paint_menu_colors(widget: QWidget, background: str, foreground: str) -> None:
    palette = widget.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor(background))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(foreground))
    widget.setPalette(palette)
    widget.setAutoFillBackground(True)


class _PriorityValueRow(QWidget):
    """Priority menu row colored like the card combo. A QAction cannot paint its background."""

    def __init__(self, value: int, *, checked: bool) -> None:
        super().__init__()
        self.setObjectName("priorityMenuRow")
        self._action: QWidgetAction | None = None
        background = priority_color_hex(value)
        foreground = contrast_foreground(background)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 12, 4)
        layout.setSpacing(6)
        mark = QLabel("✓" if checked else "")
        mark.setObjectName("priorityMenuMark")
        mark.setFixedWidth(20)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        value_label = QLabel(str(value))
        value_label.setObjectName("priorityMenuValue")
        value_label.setAlignment(
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        )
        layout.addWidget(mark)
        layout.addWidget(value_label, 1)
        self.setStyleSheet(
            "QWidget#priorityMenuRow {"
            f" background-color: {background}; color: {foreground};"
            "}"
            "QWidget#priorityMenuRow QLabel {"
            f" background-color: {background}; color: {foreground};"
            "}"
        )
        for colored in (self, mark, value_label):
            _paint_menu_colors(colored, background, foreground)
        mark.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        value_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def bind_action(self, action: QWidgetAction) -> None:
        self._action = action

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        inside = self.rect().contains(event.position().toPoint())
        if (
            event.button() == Qt.MouseButton.LeftButton
            and inside
            and self._action is not None
        ):
            self._action.trigger()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class MainWindow(QMainWindow):
    def __init__(
        self,
        service: TaskService,
        settings: Settings,
        settings_store: SettingsStore,
        source_host=None,
    ) -> None:
        super().__init__()
        self.service = service
        self.settings = settings
        self.settings_store = settings_store
        self.source_host = source_host
        self._show_hidden = False
        self._show_archive = False
        self._cell_value_menu: QMenu | None = None
        self._search_query = ""
        self._update_thread: QThread | None = None
        self._finished_update_threads: list[QThread] = []
        self._update_worker: (
            UpdateCheckWorker
            | UpdateDownloadWorker
            | ModuleUpdateCheckWorker
            | ModuleUpdateDownloadWorker
            | None
        ) = None
        self._download_worker: UpdateDownloadWorker | None = None
        self._update_busy = False
        self._update_quiet = False
        self._on_update_check_done = None
        self._skip_module_updates_this_session = False
        self._pending_update_path: Path | None = None
        self._reminders_window: RemindersWindow | None = None
        self._notified_occurrences: set[tuple[int, str]] = set()
        self._session_started_at = datetime.now()
        self._reminder_tray: QSystemTrayIcon | None = None
        self._event_sound_player = EventSoundPlayer(self)
        self._update_ui: SettingsDialog | None = None
        self._bulk_refresh_running = False
        self._bulk_refresh_cancel = False
        self._notify_popup: ReminderNotifyDialog | None = None
        self._notify_queue: list[tuple] = []
        self._notify_over_editor = False
        self._dropdown_mode = False
        # Test harness sets this before it closes the window: no modal prompt,
        # and no QApplication.quit() of the shared test application.
        self._close_without_quit = False
        self._source_io_depth = 0
        self._shutdown_requested = False
        self._quit_after_io = False
        self._project_table: QTableWidget | None = None
        self._task_tab_close_connected = False
        self._non_modal_editors: dict[tuple[int, str], MarkdownEditDialog] = {}

        self.setWindowTitle("TaskManager")
        self.resize(1360, 640)

        self._build_toolbar()
        self._build_central()
        self._build_shortcuts()
        self._build_tab_shortcuts()
        self._sync_mode_actions()
        self._setup_reminder_notifications()

        self.reload_projects()
        self._check_missing_folders()

    def _build_toolbar(self) -> None:
        tb = QToolBar("Главная")
        tb.setMovable(False)
        tb.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.addToolBar(tb)

        self.act_add_project = QAction("Проект", self)
        self.act_add_project.triggered.connect(self.add_project)
        tb.addAction(self.act_add_project)

        self.act_add_task = QAction("Заявка", self)
        self.act_add_task.triggered.connect(self.add_task)
        tb.addAction(self.act_add_task)

        self.act_import_source = QAction("Импорт…", self)
        self.act_import_source.triggered.connect(self.import_from_source)
        tb.addAction(self.act_import_source)

        self.act_refresh_all_source = QAction("Обновить все…", self)
        self.act_refresh_all_source.triggered.connect(self._on_refresh_action)
        tb.addAction(self.act_refresh_all_source)

        self.act_edit = QAction("Изменить", self)
        self.act_edit.triggered.connect(self.edit_selected_task)
        tb.addAction(self.act_edit)

        self.act_archive = QAction("В архив", self)
        self.act_archive.triggered.connect(self.archive_selected_task)
        tb.addAction(self.act_archive)

        self.act_restore = QAction("Вернуть", self)
        self.act_restore.triggered.connect(self.restore_selected_task)
        tb.addAction(self.act_restore)

        self.act_hide = QAction("Скрыть", self)
        self.act_hide.triggered.connect(self.hide_selected_tasks)
        tb.addAction(self.act_hide)

        self.act_unhide = QAction("Показать", self)
        self.act_unhide.triggered.connect(self.unhide_selected_tasks)
        tb.addAction(self.act_unhide)

        self.act_delete = QAction("Удалить", self)
        self.act_delete.triggered.connect(self.delete_selected_task)
        tb.addAction(self.act_delete)

        self.act_open_folder = QAction("Открыть папку", self)
        self.act_open_folder.triggered.connect(self.open_selected_folder)
        tb.addAction(self.act_open_folder)

        tb.addSeparator()

        self.act_reminders = QAction("Календарь", self)
        self.act_reminders.triggered.connect(self.open_reminders)
        tb.addAction(self.act_reminders)

        self.act_export = QAction("Excel…", self)
        self.act_export.triggered.connect(self.export_excel)
        tb.addAction(self.act_export)

        self.act_settings = QAction("Настройки", self)
        self.act_settings.triggered.connect(self.open_settings)
        tb.addAction(self.act_settings)

    def _build_central(self) -> None:
        central = QWidget()
        layout = QVBoxLayout(central)

        search_row = QHBoxLayout()
        search_row.addWidget(QLabel("Поиск:"))
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Номер, описание или комментарий…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._on_search_changed)
        search_row.addWidget(self.search_edit)

        self.hidden_cb = QCheckBox("Скрытые")
        self.hidden_cb.setChecked(False)
        self.hidden_cb.toggled.connect(self._on_hidden_toggled)
        search_row.addWidget(self.hidden_cb)

        self.archive_cb = QCheckBox("Архив")
        self.archive_cb.setChecked(False)
        self.archive_cb.toggled.connect(self._on_archive_toggled)
        search_row.addWidget(self.archive_cb)
        layout.addLayout(search_row)

        palette_row = QHBoxLayout()
        palette_row.addWidget(QLabel("Цвет:"))
        self.palette_host = QWidget()
        self.palette_layout = QHBoxLayout(self.palette_host)
        self.palette_layout.setContentsMargins(0, 0, 0, 0)
        self.palette_layout.setSpacing(4)
        palette_row.addWidget(self.palette_host)
        palette_row.addStretch()
        layout.addLayout(palette_row)
        self._rebuild_color_palette()

        self._project_bar = QWidget()
        project_bar_layout = QHBoxLayout(self._project_bar)
        project_bar_layout.setContentsMargins(0, 0, 0, 0)
        project_bar_layout.addWidget(QLabel("Проект:"))
        self.project_combo = QComboBox()
        self.project_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents
        )
        self.project_combo.currentIndexChanged.connect(self._on_project_combo_changed)
        project_bar_layout.addWidget(self.project_combo, 1)
        project_bar_layout.addStretch()
        layout.addWidget(self._project_bar)
        self._project_bar.hide()

        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(False)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        tab_bar = self.tabs.tabBar()
        tab_bar.setMovable(True)
        tab_bar.tabMoved.connect(self._on_tab_moved)
        tab_bar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        tab_bar.customContextMenuRequested.connect(self._show_tab_context_menu)
        layout.addWidget(self.tabs)

        self._update_panel = QWidget()
        update_row = QHBoxLayout(self._update_panel)
        update_row.setContentsMargins(0, 0, 0, 0)
        self._update_label = QLabel("Загрузка обновления…")
        self._update_progress = QProgressBar()
        self._update_progress.setMinimum(0)
        self._update_progress.setMaximum(100)
        self._update_progress.setValue(0)
        self._update_cancel_btn = QPushButton("Отмена")
        self._update_cancel_btn.setObjectName("secondaryButton")
        self._update_cancel_btn.clicked.connect(self._cancel_update_download)
        self._update_restart_btn = QPushButton("Установить и закрыть")
        self._update_restart_btn.clicked.connect(self._restart_with_update)
        self._update_restart_btn.hide()
        update_row.addWidget(self._update_label, stretch=1)
        update_row.addWidget(self._update_progress, stretch=2)
        update_row.addWidget(self._update_cancel_btn)
        update_row.addWidget(self._update_restart_btn)
        self._update_panel.hide()
        layout.addWidget(self._update_panel)

        self._bulk_refresh_panel = QWidget()
        bulk_row = QHBoxLayout(self._bulk_refresh_panel)
        bulk_row.setContentsMargins(0, 0, 0, 0)
        self._bulk_refresh_label = QLabel("Обновление…")
        self._bulk_refresh_progress = QProgressBar()
        self._bulk_refresh_progress.setMinimum(0)
        self._bulk_refresh_progress.setMaximum(1)
        self._bulk_refresh_progress.setValue(0)
        self._bulk_refresh_cancel_btn = QPushButton("Отмена")
        self._bulk_refresh_cancel_btn.setObjectName("secondaryButton")
        self._bulk_refresh_cancel_btn.clicked.connect(self._cancel_bulk_refresh)
        bulk_row.addWidget(self._bulk_refresh_label, stretch=1)
        bulk_row.addWidget(self._bulk_refresh_progress, stretch=2)
        bulk_row.addWidget(self._bulk_refresh_cancel_btn)
        self._bulk_refresh_panel.hide()
        layout.addWidget(self._bulk_refresh_panel)

        self.setCentralWidget(central)
        self._selection_count = QLabel("Заявок: 0")
        self._selection_count.setObjectName("selectionCount")
        self.statusBar().addPermanentWidget(self._selection_count)
        self.statusBar().clearMessage()

    def _status_result(self, message: str) -> None:
        """Outcome on the left. Fades; the counter on the right stays."""
        self.statusBar().showMessage(message, STATUS_RESULT_MS)

    def _status_progress(self, message: str) -> None:
        """Import or update progress. Stays until the next line or a result."""
        self.statusBar().showMessage(message)

    def _rebuild_color_palette(self) -> None:
        while self.palette_layout.count():
            item = self.palette_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        none_btn = ColorSwatchButton("#e2e8f0", tooltip="Без цвета")
        none_btn.setText("∅")
        none_btn.setStyleSheet(
            "QToolButton { background-color: #e2e8f0; border: 1px dashed #64748b; "
            "border-radius: 3px; color: #64748b; font-size: 11px; }"
            "QToolButton:hover { border: 2px solid #0f766e; }"
        )
        none_btn.clicked.connect(lambda: self._apply_color_to_selection(None))
        self.palette_layout.addWidget(none_btn)

        for name, hex_color in self.settings.colors.items():
            removable = name not in BASE_COLOR_NAMES
            btn = ColorSwatchButton(
                hex_color, tooltip=name, removable=removable
            )
            btn.clicked.connect(
                lambda checked=False, c=hex_color: self._apply_color_to_selection(c)
            )
            if removable:
                btn.set_remove_handler(
                    lambda n=name: self._remove_custom_color(n)
                )
            self.palette_layout.addWidget(btn)

        add_btn = QToolButton()
        add_btn.setText("+")
        add_btn.setToolTip("Добавить цвет")
        add_btn.setFixedSize(SWATCH_SIZE, SWATCH_SIZE)
        add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_btn.setObjectName("secondaryButton")
        add_btn.clicked.connect(self._add_custom_color)
        self.palette_layout.addWidget(add_btn)
        self.palette_layout.addStretch()

    def _apply_color_to_selection(self, color: str | None) -> None:
        task_ids = self._active_task_ids()
        if not task_ids:
            self._status_result("Выберите заявку, чтобы задать цвет")
            return
        errors: list[str] = []
        updated = 0
        for task_id in task_ids:
            try:
                if color is None:
                    self.service.update_task(
                        task_id, UpdateTaskRequest(clear_color=True)
                    )
                else:
                    self.service.update_task(
                        task_id, UpdateTaskRequest(color=color)
                    )
                updated += 1
            except ServiceError as exc:
                number = self._task_number_for_error(task_id)
                errors.append(f"{number}: {exc}")
        self.reload_current_tab()
        if errors:
            QMessageBox.warning(
                self,
                "Ошибка",
                "Не удалось изменить цвет у части заявок:\n"
                + "\n".join(errors[:10]),
            )
        elif updated:
            self._status_result(
                "Цвет обновлён"
                if updated == 1
                else f"Цвет обновлён для заявок: {updated}"
            )

    def _task_number_for_error(self, task_id: int) -> str:
        try:
            return self.service.get_task(task_id).number
        except ServiceError:
            return f"#{task_id}"

    def _active_task_ids(self) -> list[int]:
        """Tasks the toolbar and context actions should act on.

        In dropdown mode a focused task tab is the single active task;
        otherwise the selection in the current table.
        """
        if self._dropdown_mode:
            index = self.tabs.currentIndex()
            if index > 0:
                data = self.tabs.tabBar().tabData(index)
                if data is not None:
                    return [int(data)]
        return self.selected_task_ids()

    def _active_task_id(self) -> int | None:
        ids = self._active_task_ids()
        return ids[0] if len(ids) == 1 else None

    def _require_single_task_id(self) -> int | None:
        ids = self._active_task_ids()
        if len(ids) != 1:
            QMessageBox.information(self, "Уведомление", MSG_SELECT_ONE)
            return None
        return ids[0]

    def _add_custom_color(self) -> None:
        initial = QColor("#cccccc")
        color = QColorDialog.getColor(initial, self, "Выберите цвет")
        if not color.isValid():
            return
        hex_color = color.name()
        name = hex_color
        suffix = 2
        while name in self.settings.colors:
            name = f"{hex_color} ({suffix})"
            suffix += 1
        self.settings.colors[name] = hex_color
        self.settings_store.save(self.settings)
        self._rebuild_color_palette()
        self._apply_color_to_selection(hex_color)

    def _remove_custom_color(self, name: str) -> None:
        if name in BASE_COLOR_NAMES:
            return
        self.settings.colors.pop(name, None)
        self.settings_store.save(self.settings)
        self._rebuild_color_palette()

    def _build_shortcuts(self) -> None:
        for sc in getattr(self, "_shortcuts", []):
            sc.setParent(None)
            sc.deleteLater()
        self._shortcuts: list[QShortcut] = []
        hotkeys = normalize_hotkeys(self.settings.hotkeys)
        mapping = {
            "focus_search": self.focus_search,
            "add_task": self.add_task,
            "reload_current_tab": self.reload_current_tab,
        }
        for action_id, slot in mapping.items():
            seq = QKeySequence(hotkeys[action_id])
            self._shortcuts.append(QShortcut(seq, self, activated=slot))

    def focus_search(self) -> None:
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    def _build_tab_shortcuts(self) -> None:
        close_sc = QShortcut(QKeySequence("Ctrl+W"), self)
        close_sc.activated.connect(self._close_current_task_tab)
        next_sc = QShortcut(QKeySequence("Ctrl+Tab"), self)
        next_sc.activated.connect(self._next_task_tab)
        prev_sc = QShortcut(QKeySequence("Ctrl+Shift+Tab"), self)
        prev_sc.activated.connect(self._prev_task_tab)
        next_pg = QShortcut(QKeySequence("Ctrl+PgDown"), self)
        next_pg.activated.connect(self._next_task_tab)
        prev_pg = QShortcut(QKeySequence("Ctrl+PgUp"), self)
        prev_pg.activated.connect(self._prev_task_tab)

    def _close_current_task_tab(self) -> None:
        if not self._dropdown_mode:
            return
        index = self.tabs.currentIndex()
        if index > 0:
            self._on_task_tab_close_requested(index)

    def _next_task_tab(self) -> None:
        if not self._dropdown_mode or self.tabs.count() <= 1:
            return
        index = self.tabs.currentIndex() + 1
        if index >= self.tabs.count():
            index = 0
        self.tabs.setCurrentIndex(index)

    def _prev_task_tab(self) -> None:
        if not self._dropdown_mode or self.tabs.count() <= 1:
            return
        index = self.tabs.currentIndex() - 1
        if index < 0:
            index = self.tabs.count() - 1
        self.tabs.setCurrentIndex(index)

    def _sync_mode_actions(self) -> None:
        archive = self._show_archive
        hidden = self._show_hidden
        self.act_add_task.setEnabled(not archive)
        self.act_import_source.setEnabled(
            not archive and not self._bulk_refresh_running
        )
        active_task_id = self._active_task_id() if self._dropdown_mode else None
        if active_task_id is not None:
            self.act_refresh_all_source.setText("Обновить")
            task_has_source = False
            try:
                task_has_source = self.service.get_task(active_task_id).has_source
            except ServiceError:
                task_has_source = False
            self.act_refresh_all_source.setEnabled(
                not archive and not self._bulk_refresh_running and task_has_source
            )
        else:
            self.act_refresh_all_source.setText("Обновить все…")
            self.act_refresh_all_source.setEnabled(
                not archive
                and not self._bulk_refresh_running
                and self._visible_source_task_count() > 0
            )
        self.act_archive.setVisible(not archive)
        self.act_restore.setVisible(archive)
        self.act_hide.setVisible(not archive and not hidden)
        self.act_unhide.setVisible(not archive and hidden)
        self.act_edit.setEnabled(not archive)
        self.act_delete.setEnabled(not archive)
        self.act_delete.setVisible(not archive)

    # --- data loading ---

    def reload_projects(self) -> None:
        if self.settings.project_display_mode == PROJECT_DISPLAY_DROPDOWN:
            self._reload_dropdown()
        else:
            self._reload_tabs()

    def _reload_tabs(self) -> None:
        self._dropdown_mode = False
        self._project_table = None
        self._project_bar.hide()
        self.tabs.setTabsClosable(False)
        if self._task_tab_close_connected:
            self.tabs.tabCloseRequested.disconnect(self._on_task_tab_close_requested)
            self._task_tab_close_connected = False
        current_id = self.current_project_id()
        self.tabs.blockSignals(True)
        self.tabs.tabBar().blockSignals(True)
        self.tabs.clear()
        for project in self.service.list_projects():
            table = self._make_table(project)
            self.tabs.addTab(table, project.name)
            self.tabs.tabBar().setTabData(self.tabs.count() - 1, project.id)
        self.tabs.tabBar().blockSignals(False)
        self.tabs.blockSignals(False)

        if current_id is not None:
            for i in range(self.tabs.count()):
                if self.tabs.tabBar().tabData(i) == current_id:
                    self.tabs.setCurrentIndex(i)
                    break
        elif self.tabs.count():
            self.tabs.setCurrentIndex(0)
        self.reload_current_tab()

    def _reload_dropdown(self) -> None:
        self._dropdown_mode = True
        self._project_bar.show()
        previous_id = self.current_project_id()
        projects = self.service.list_projects()

        self.project_combo.blockSignals(True)
        self.project_combo.clear()
        for project in projects:
            self.project_combo.addItem(project.name, project.id)
        self.project_combo.blockSignals(False)

        self.tabs.setTabsClosable(True)
        if not self._task_tab_close_connected:
            self.tabs.tabCloseRequested.connect(self._on_task_tab_close_requested)
            self._task_tab_close_connected = True
        self._rebuild_task_tabs(previous_id)

    def _rebuild_task_tabs(self, project_id: int | None) -> None:
        """Rebuild the dropdown-mode tab bar: permanent «Заявки» + task tabs."""
        self.tabs.blockSignals(True)
        self.tabs.tabBar().blockSignals(True)
        self.tabs.clear()
        self._project_table = self._make_table(None)
        self.tabs.addTab(self._project_table, "Заявки")
        self.tabs.tabBar().setTabData(0, None)
        close_btn = self.tabs.tabBar().tabButton(
            0, QTabBar.ButtonPosition.RightSide
        )
        if close_btn is not None:
            self.tabs.tabBar().setTabButton(
                0, QTabBar.ButtonPosition.RightSide, None
            )
        self.tabs.tabBar().blockSignals(False)
        self.tabs.blockSignals(False)
        # Select the project (preserve previous selection if still present)
        target = project_id
        if target is None:
            first = self.service.list_projects()
            if first:
                target = first[0].id
        idx = self.project_combo.findData(target)
        self.project_combo.blockSignals(True)
        self.project_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.project_combo.blockSignals(False)
        self._fill_project_table()

    def _on_project_combo_changed(self, _index: int) -> None:
        if not self._dropdown_mode:
            return
        self._fill_project_table()
        self._refresh_task_tab_labels()

    def _on_task_tab_close_requested(self, index: int, *, force: bool = False) -> bool:
        """Close one task tab. False when the user cancels, so a batch stops."""
        if index <= 0:
            return True
        widget = self.tabs.widget(index)
        if not force and isinstance(widget, _TaskDetailTab) and widget.is_dirty():
            answer = self._ask_save_discard_or_cancel()
            if answer == "save":
                if not widget.save_all():
                    return True
            elif answer == "cancel":
                return False
        self.tabs.removeTab(index)
        if widget is not None:
            widget.deleteLater()
        self._sync_mode_actions()
        return True

    def _close_task_tabs(
        self, *, keep_current: bool = False, right: bool = False, left: bool = False
    ) -> None:
        """Close task tabs (index 0 «Заявки» is never closed)."""
        current = self.tabs.currentIndex()
        for index in range(self.tabs.count() - 1, 0, -1):
            if right and index <= current:
                continue
            if left and index >= current:
                continue
            if keep_current and index == current:
                continue
            if not self._on_task_tab_close_requested(index):
                return

    def _fill_project_table(self) -> None:
        if not self._dropdown_mode or self._project_table is None:
            return
        project_id = self.current_project_id()
        if project_id is None:
            self._update_selection_counter()
            return
        project = next(
            (p for p in self.service.list_projects() if p.id == project_id),
            None,
        )
        if project is None:
            self.reload_projects()
            return
        section, order = _sort_indicator(project)
        header = self._project_table.horizontalHeader()
        header.blockSignals(True)
        header.setSortIndicator(section, order)
        header.blockSignals(False)
        self._fill_table(self._project_table, project)

    # Alias used by older tests
    def reload_directories(self) -> None:
        self.reload_projects()

    def reload_current_tab(self) -> None:
        if self._dropdown_mode:
            self._fill_project_table()
            return
        idx = self.tabs.currentIndex()
        if idx < 0:
            self._update_selection_counter()
            return
        project_id = self.tabs.tabBar().tabData(idx)
        project = next(
            (p for p in self.service.list_projects() if p.id == project_id),
            None,
        )
        if project is None:
            self.reload_projects()
            return
        table = self.tabs.widget(idx)
        assert isinstance(table, QTableWidget)
        self._fill_table(table, project)

    def _make_table(self, project: Project | None = None) -> QTableWidget:
        table = QTableWidget(0, 6)
        table.setHorizontalHeaderLabels(
            ["Приоритет", "Номер", "Статус", "Срок", "Описание", "Комментарий"]
        )
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setAlternatingRowColors(False)
        table.setSortingEnabled(True)
        header = table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(COL_PRIORITY, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_NUMBER, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_DATE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(COL_DESCRIPTION, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(COL_COMMENT, QHeaderView.ResizeMode.Stretch)
        header.resizeSection(COL_DESCRIPTION, DESC_COL_WIDTH)
        header.setMinimumSectionSize(60)
        header.setSortIndicatorShown(True)
        section, order = _sort_indicator(project)
        header.blockSignals(True)
        header.setSortIndicator(section, order)
        header.blockSignals(False)
        if project is not None and project.id is not None:
            project_id = project.id
            header.sortIndicatorChanged.connect(
                lambda logical, sort_order, pid=project_id: self._on_table_sort_changed(
                    pid, logical, sort_order
                )
            )
        table.verticalHeader().setVisible(False)
        table.doubleClicked.connect(self._on_table_double_clicked)
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(
            lambda pos, t=table: self._show_context_menu(t, pos)
        )
        delete_shortcut = QShortcut(QKeySequence.StandardKey.Delete, table)
        delete_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        delete_shortcut.activated.connect(self.delete_selected_task)
        table.itemSelectionChanged.connect(
            lambda t=table: self._on_table_selection_changed(t)
        )
        return table

    def _on_table_sort_changed(self, project_id: int, section: int, order: Qt.SortOrder) -> None:
        column = _SORT_COLUMN_KEYS.get(section)
        if column is None:
            return
        direction = "desc" if order == Qt.SortOrder.DescendingOrder else "asc"
        try:
            self.service.set_table_sort(project_id, column, direction)
        except ServiceError as exc:
            logger.debug("Save table sort failed: %s", exc)

    def _fill_table(self, table: QTableWidget, project: Project) -> None:
        query = self._search_query or None
        tasks = self.service.list_tasks(
            project.id,  # type: ignore[arg-type]
            only_hidden=self._show_hidden,
            archived=self._show_archive,
            query=query,
            bodies=False,
        )

        table.setSortingEnabled(False)
        table.setRowCount(0)
        today = date.today()
        missed_ids = self.service.task_ids_with_missed_reminders()
        all_cols = (
            COL_PRIORITY,
            COL_NUMBER,
            COL_STATUS,
            COL_DATE,
            COL_DESCRIPTION,
            COL_COMMENT,
        )
        for task in tasks:
            row = table.rowCount()
            table.insertRow(row)

            priority_item = SortableItem(str(task.priority))
            priority_item.setData(TASK_ID_ROLE, task.id)
            priority_item.setData(SORT_ROLE, task.priority)
            priority_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(row, COL_PRIORITY, priority_item)

            number_text = task.number
            if task.id in missed_ids:
                number_text = f"● {task.number}"
            number_item = SortableItem(number_text)
            number_item.setData(TASK_ID_ROLE, task.id)
            number_item.setData(SORT_ROLE, natural_sort_key(task.number))
            if task.id in missed_ids:
                number_item.setToolTip("Есть пропущенное событие")
            table.setItem(row, COL_NUMBER, number_item)

            status_text = task.display_status
            status_item = SortableItem(status_text)
            status_item.setData(SORT_ROLE, status_text.casefold())
            table.setItem(row, COL_STATUS, status_item)

            date_text = task.date_end.strftime("%d.%m.%Y") if task.date_end else ""
            date_item = SortableItem(date_text)
            date_item.setData(
                SORT_ROLE,
                task.date_end.toordinal() if task.date_end else 0,
            )
            table.setItem(row, COL_DATE, date_item)

            desc_plain = task.description_plain
            desc_item = SortableItem(truncate_plain(desc_plain))
            desc_item.setData(TASK_ID_ROLE, task.id)
            desc_item.setData(SORT_ROLE, desc_plain.casefold())
            table.setItem(row, COL_DESCRIPTION, desc_item)

            comment_plain = task.comment_plain
            comment_item = SortableItem(truncate_plain(comment_plain))
            comment_item.setData(TASK_ID_ROLE, task.id)
            comment_item.setData(SORT_ROLE, comment_plain.casefold())
            table.setItem(row, COL_COMMENT, comment_item)

            if task.color:
                row_bg = QColor(task.color)
                fg = QColor(contrast_foreground(task.color))
                for col in all_cols:
                    item = table.item(row, col)
                    if item:
                        item.setBackground(row_bg)
                        item.setForeground(fg)

            if self.settings.show_priority_colors:
                priority_hex = priority_color_hex(task.priority)
                priority_item.setBackground(QColor(priority_hex))
                priority_item.setForeground(QColor(contrast_foreground(priority_hex)))

            if self.settings.highlight_warnings and is_deadline_warning(
                task.date_end,
                today=today,
                lead_days=self.settings.warning_lead_days,
            ):
                date_item.setForeground(QColor(self.settings.warning_color))

            if task.has_source:
                mark = source_status_mark_color(
                    self.settings.source_status_highlights,
                    task.source_module_id,
                    task.source_status_id,
                )
            else:
                mark = workflow_status_mark_color(
                    self.settings.highlight_workflow_statuses,
                    self.settings.workflow_status_colors,
                    task.workflow_status,
                )
            if mark:
                status_item.setIcon(status_mark_icon(mark))

        table.setSortingEnabled(True)
        header = table.horizontalHeader()
        if header.sectionSize(COL_DESCRIPTION) < DESC_COL_WIDTH // 2:
            header.resizeSection(COL_DESCRIPTION, DESC_COL_WIDTH)
        table.sortItems(header.sortIndicatorSection(), header.sortIndicatorOrder())
        self._sync_mode_actions()
        self._update_selection_counter()

    def _bind_draft_images(self, dialog: TaskDialog, project_id: int) -> None:
        dialog.set_images_dir_provider(
            lambda: self._ensure_draft_images_dir(project_id, dialog),
            lambda: self._locate_draft_images_dir(project_id, dialog),
        )

    def _draft_task_folder(self, project_id: int, number: str) -> Path:
        cleaned = number.strip()
        if not cleaned:
            raise ServiceError("Введите номер заявки, чтобы вставить изображение")
        folder_name = make_folder_name(cleaned)
        if not folder_name:
            raise ServiceError("Номер заявки содержит только недопустимые символы")
        return self.service.project_folder_path(project_id) / folder_name

    def _ensure_draft_images_dir(self, project_id: int, dialog: TaskDialog) -> Path:
        folder = self._draft_task_folder(project_id, dialog.number)
        folder.mkdir(parents=True, exist_ok=True)
        images = folder / IMAGES_DIR_NAME
        images.mkdir(parents=True, exist_ok=True)
        dialog.prepared_image_number = dialog.number.strip()
        dialog.create_folder_cb.setChecked(True)
        return images

    def _locate_draft_images_dir(
        self, project_id: int, dialog: TaskDialog
    ) -> Path | None:
        number = (dialog.prepared_image_number or "").strip()
        if not number:
            return None
        images = self._draft_task_folder(project_id, number) / IMAGES_DIR_NAME
        return images if images.is_dir() else None

    def _finalize_prepared_folder(self, project_id: int, dialog: TaskDialog) -> bool:
        prepared = (dialog.prepared_image_number or "").strip()
        if not prepared:
            return False
        final = dialog.number.strip()
        if prepared != final:
            source = self._draft_task_folder(project_id, prepared)
            dest = self._draft_task_folder(project_id, final)
            if source.is_dir() and source != dest:
                if dest.exists():
                    raise ServiceError(f"Папка заявки уже существует: {dest}")
                source.rename(dest)
            dialog.prepared_image_number = final
        return True

    def _ensure_task_images_dir(self, task_id: int) -> Path:
        images = self.service.open_task_folder(task_id) / IMAGES_DIR_NAME
        images.mkdir(parents=True, exist_ok=True)
        return images

    def _locate_task_images_dir(self, task_id: int) -> Path | None:
        task = self.service.get_task(task_id)
        if not task.has_folder:
            return None
        return self.service.task_folder_path(task_id) / IMAGES_DIR_NAME

    def _html_with_inline_images(self, task_id: int, html: str) -> str:
        return apply_markdown_images_for_task(self.service, task_id, html)

    def _save_task_html(
        self,
        task_id: int,
        *,
        description: str | None = None,
        comment: str | None = None,
    ) -> None:
        try:
            if description is not None:
                description = self._html_with_inline_images(task_id, description)
            if comment is not None:
                comment = self._html_with_inline_images(task_id, comment)
            self.service.update_task(
                task_id,
                UpdateTaskRequest(description=description, comment=comment),
            )
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        self.reload_current_tab()

    def _on_table_double_clicked(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        if self._show_archive and not self._dropdown_mode:
            return
        if self._dropdown_mode:
            task_id = self._require_single_task_id()
            if task_id is not None:
                self._open_task_tab(task_id)
            return
        if index.column() in (COL_DESCRIPTION, COL_COMMENT):
            self._edit_selected_rich_field(index.column())
        else:
            self.edit_selected_task()

    def _edit_selected_rich_field(self, column: int) -> None:
        if self._show_archive:
            QMessageBox.information(
                self, "Уведомление", "Архивные заявки нельзя редактировать — сначала верните"
            )
            return
        task_id = self._require_single_task_id()
        if task_id is None:
            return
        try:
            task = self.service.get_task(task_id)
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        field = "description" if column == COL_DESCRIPTION else "comment"
        key = (task_id, field)
        existing = self._non_modal_editors.get(key)
        if existing is not None:
            existing.show()
            existing.raise_()
            existing.activateWindow()
            return
        if column == COL_DESCRIPTION:
            title = f"Описание — №{task.number}"
            html = task.description
            files_dir = (
                source_files_dir(self.service.task_folder_path(task_id))
                if task.has_folder
                else None
            )
            show_files = True
        else:
            title = f"Комментарий — №{task.number}"
            html = task.comment
            files_dir = None
            show_files = False
        if not self._make_room_for_editor():
            return
        dialog = MarkdownEditDialog(
            self,
            title=title,
            markdown=html,
            ensure_images_dir=lambda: self._ensure_task_images_dir(task_id),
            images_dir=self._locate_task_images_dir(task_id),
            source_files_dir=files_dir,
            show_source_files_button=show_files,
            image_preview_width=self.settings.image_preview_width,
            on_save=lambda md, tid=task_id, fld=field: self._save_non_modal_editor(
                tid, fld, md
            ),
            open_task=self.open_task_by_number,
        )
        self._register_non_modal_editor(key, dialog)
        dialog.show()

    def _make_room_for_editor(self) -> bool:
        """Close the oldest open editor when the limit is reached.

        Returns False when the oldest editor refused to close (unsaved changes).
        """
        limit = self.settings.non_modal_editor_limit
        while len(self._non_modal_editors) >= limit:
            oldest_key = next(iter(self._non_modal_editors))
            oldest = self._non_modal_editors[oldest_key]
            oldest.close()
            if oldest_key in self._non_modal_editors:
                return False
        return True

    def _register_non_modal_editor(
        self, key: tuple[int, str], dialog: MarkdownEditDialog
    ) -> None:
        self._non_modal_editors[key] = dialog
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.destroyed.connect(
            lambda _obj=None, k=key: self._non_modal_editors.pop(k, None)
        )

    def _save_non_modal_editor(self, task_id: int, field: str, markdown: str) -> bool:
        try:
            if field == "description":
                description = self._html_with_inline_images(task_id, markdown)
                comment = None
            else:
                description = None
                comment = self._html_with_inline_images(task_id, markdown)
            self.service.update_task(
                task_id,
                UpdateTaskRequest(description=description, comment=comment),
            )
        except ServiceError as exc:
            logger.debug("Non-modal editor save failed id=%s: %s", task_id, exc)
            QMessageBox.warning(self, "Ошибка", str(exc))
            return False
        self._reload_preserving_selection()
        return True

    def _reload_preserving_selection(self) -> None:
        ids = set(self.selected_task_ids())
        self.reload_current_tab()
        table = self.current_table()
        if table is None or not ids:
            return
        model = table.model()
        if model is None:
            return
        selection = table.selectionModel()
        if selection is None:
            return
        flags = (
            QItemSelectionModel.SelectionFlag.Select
            | QItemSelectionModel.SelectionFlag.Rows
        )
        for row in range(table.rowCount()):
            item = table.item(row, COL_NUMBER)
            if item is None:
                continue
            value = item.data(TASK_ID_ROLE)
            if value is not None and int(value) in ids:
                selection.select(model.index(row, COL_NUMBER), flags)

    # --- selection helpers ---

    def current_project_id(self) -> int | None:
        if self._dropdown_mode:
            data = self.project_combo.currentData()
            return int(data) if data is not None else None
        idx = self.tabs.currentIndex()
        if idx < 0:
            return None
        data = self.tabs.tabBar().tabData(idx)
        return int(data) if data is not None else None

    def current_directory_id(self) -> int | None:
        return self.current_project_id()

    def current_table(self) -> QTableWidget | None:
        if self._dropdown_mode:
            return self._project_table
        widget = self.tabs.currentWidget()
        return widget if isinstance(widget, QTableWidget) else None

    def selected_task_id(self) -> int | None:
        ids = self.selected_task_ids()
        return ids[0] if ids else None

    def selected_task_ids(self) -> list[int]:
        table = self.current_table()
        if table is None:
            return []
        model = table.selectionModel()
        if model is None:
            return []
        ids: list[int] = []
        seen: set[int] = set()
        for index in model.selectedRows(COL_NUMBER):
            item = table.item(index.row(), COL_NUMBER)
            if item is None:
                continue
            value = item.data(TASK_ID_ROLE)
            if value is None:
                continue
            task_id = int(value)
            if task_id in seen:
                continue
            seen.add(task_id)
            ids.append(task_id)
        return ids

    def _on_table_selection_changed(self, table: QTableWidget) -> None:
        if self.current_table() is not table:
            return
        self._update_selection_counter()

    def _update_selection_counter(self) -> None:
        if self._dropdown_mode and self.tabs.currentIndex() > 0:
            self._selection_count.setText("")
            return
        table = self.current_table()
        total = table.rowCount() if table is not None else 0
        selected = len(self.selected_task_ids()) if table is not None else 0
        if selected:
            self._selection_count.setText(f"Выделено {selected} из {total}")
        else:
            self._selection_count.setText(f"Заявок: {total}")

    # --- actions ---

    def add_project(self) -> None:
        dialog = ProjectDialog(self, title="Новый проект")
        if dialog.exec() != ProjectDialog.DialogCode.Accepted:
            return
        try:
            project = self.service.create_project(dialog.project_name)
        except ServiceError as exc:
            logger.debug("Create project failed: %s", exc)
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        logger.debug("UI: project created %r", dialog.project_name)
        self.reload_projects()
        if self._dropdown_mode and project.id is not None:
            idx = self.project_combo.findData(project.id)
            if idx >= 0:
                self.project_combo.setCurrentIndex(idx)

    def add_directory(self) -> None:
        self.add_project()

    def rename_current_project(self) -> None:
        project_id = self.current_project_id()
        if project_id is None:
            return
        project = next(
            (p for p in self.service.list_projects() if p.id == project_id),
            None,
        )
        if project is None:
            return
        dialog = ProjectDialog(
            self,
            name=project.name,
            title="Изменить проект",
        )
        if dialog.exec() != ProjectDialog.DialogCode.Accepted:
            return
        try:
            self.service.rename_project(project_id, dialog.project_name)
        except ServiceError as exc:
            logger.debug("Rename project failed: %s", exc)
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        logger.debug(
            "UI: project renamed id=%s -> %r", project_id, dialog.project_name
        )
        self.reload_projects()

    def open_current_project_folder(self) -> None:
        project_id = self.current_project_id()
        if project_id is None:
            return
        try:
            path = self.service.project_folder_path(project_id)
            open_target(str(path))
        except (ServiceError, PlatformOpenError) as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))

    def delete_current_project(self) -> None:
        project_id = self.current_project_id()
        if project_id is None:
            return
        answer = QMessageBox.question(
            self,
            "Удаление",
            "Удалить проект? Активные заявки должны быть заархивированы заранее.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.service.delete_project(project_id, remove_folder=True)
        except ServiceError as exc:
            logger.debug("Delete project failed: %s", exc)
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        logger.debug("UI: project deleted id=%s", project_id)
        self.reload_projects()

    def add_task(self) -> None:
        if self._show_archive:
            QMessageBox.information(
                self, "Уведомление", "В режиме архива нельзя создавать заявки"
            )
            return
        project_id = self.current_project_id()
        if project_id is None:
            QMessageBox.information(self, "Уведомление", "Сначала создайте проект")
            return
        proposed: str | None = None
        initial_number = ""
        if self.settings.autonumber_on_create:
            proposed = self.service.propose_next_number(project_id)
            initial_number = proposed
        dialog = TaskDialog(
            self.settings,
            self,
            title="Новая заявка",
            folder_validator=self._make_create_folder_validator(project_id),
            initial_number=initial_number,
        )
        self._bind_draft_images(dialog, project_id)
        if dialog.exec() != TaskDialog.DialogCode.Accepted:
            return
        try:
            reuse_folder = self._finalize_prepared_folder(project_id, dialog)
            task = self.service.create_task(
                CreateTaskRequest(
                    project_id=project_id,
                    number=dialog.number,
                    proposed_number=proposed,
                    description=dialog.description,
                    comment=dialog.comment,
                    date_end=dialog.date_end,
                    color=None,
                    priority=dialog.priority,
                    hidden=dialog.hidden,
                    by_template=dialog.by_template and not reuse_folder,
                    create_notes_file=dialog.create_notes_file,
                    create_folder=dialog.create_folder,
                    links=dialog.links,
                    workflow_status=dialog.workflow_status,
                    reuse_folder=reuse_folder,
                )
            )
            new_desc = self._html_with_inline_images(
                task.id, dialog.description  # type: ignore[arg-type]
            )
            new_comment = self._html_with_inline_images(
                task.id, dialog.comment  # type: ignore[arg-type]
            )
            if new_desc != dialog.description or new_comment != dialog.comment:
                self.service.update_task(
                    task.id,  # type: ignore[arg-type]
                    UpdateTaskRequest(description=new_desc, comment=new_comment),
                )
        except ServiceError as exc:
            logger.debug("Create task failed: %s", exc)
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        logger.debug(
            "UI: task created number=%r project=%s priority=%s",
            dialog.number,
            project_id,
            dialog.priority,
        )
        self.reload_current_tab()
        if self._dropdown_mode and task.id is not None:
            self._open_task_tab(task.id)

    def import_from_source(self) -> None:
        if self.source_host is None:
            QMessageBox.information(
                self, "Импорт", "Модули источников недоступны"
            )
            return
        if self._show_archive:
            QMessageBox.information(
                self, "Уведомление", "В режиме архива нельзя создавать заявки"
            )
            return
        project_id = self.current_project_id()
        if project_id is None:
            QMessageBox.information(self, "Уведомление", "Сначала создайте проект")
            return
        if not self.source_host.enabled_modules():
            QMessageBox.information(
                self,
                "Импорт",
                "Нет включённых модулей. Установите и включите модуль в Настройках.",
            )
            return

        from taskmanager.ui.source_import_dialog import (
            SourceImportDialog,
            draft_to_dialog_kwargs,
        )

        logger.debug("UI: open import dialog project_id=%s", project_id)
        picker = SourceImportDialog(
            self.source_host, self, project_id=project_id
        )
        picker.bulk_import_requested.connect(
            lambda mid, ids, dlg=picker, pid=project_id: self._bulk_import_from_source(
                dlg, pid, mid, ids
            )
        )
        if picker.exec() != SourceImportDialog.DialogCode.Accepted:
            logger.debug("UI: import dialog cancelled")
            return
        draft = picker.draft
        module_id = picker.module_id
        if draft is None or not module_id:
            return

        kwargs = draft_to_dialog_kwargs(draft)
        dialog = TaskDialog(
            self.settings,
            self,
            folder_validator=self._make_create_folder_validator(project_id),
            source_linked=True,
            initial_source_status=(
                draft.source_status_label or draft.source_status_id or ""
            ),
            **kwargs,
        )
        self._bind_draft_images(dialog, project_id)
        if dialog.exec() != TaskDialog.DialogCode.Accepted:
            logger.debug("UI: import TaskDialog cancelled")
            return
        logger.debug(
            "UI: import create module=%s external_id=%s number=%r",
            module_id,
            draft.external_id,
            dialog.number,
        )
        from taskmanager.services.source_protocol import SourceCancelled, SourceModuleError

        try:
            reuse_folder = self._finalize_prepared_folder(project_id, dialog)
            task = self.source_host.create_task_from_draft(
                project_id=project_id,
                module_id=module_id,
                draft=draft,
                create_folder=dialog.create_folder,
                create_notes_file=dialog.create_notes_file,
                by_template=dialog.by_template and not reuse_folder,
                download_files=False,
                reuse_folder=reuse_folder,
                comment=dialog.comment,
                date_end=dialog.date_end,
                hidden=dialog.hidden,
                description=dialog.description,
                priority=dialog.priority,
                number=dialog.number,
                links=dialog.links,
                run_network=self._source_io(),
            )
            if picker.download_files:
                try:
                    self.source_host.download_task_files(  # type: ignore[union-attr]
                        task.id,
                        create_folder_if_missing=True,
                        run_network=self._source_io(),
                    )
                except SourceCancelled:
                    pass
                except Exception as exc:
                    logger.warning("Download after import: %s", exc)
                    QMessageBox.warning(
                        self,
                        "Файлы",
                        f"Заявка создана, но файлы не скачались:\n{exc}",
                    )
        except Exception as exc:
            if not isinstance(exc, (ServiceError, SourceModuleError)):
                logger.exception("Import create failed")
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        self.reload_current_tab()
        if self._dropdown_mode and task.id is not None:
            self._open_task_tab(task.id)

    def _bulk_import_from_source(
        self,
        picker,
        project_id: int,
        module_id: str,
        external_ids: list[str],
    ) -> None:
        """Create Tasks from snapshots without TaskDialog; keep picker open."""
        from taskmanager.services.source_protocol import SourceCancelled, SourceModuleError

        if self.source_host is None:
            return
        created = 0
        skipped = 0
        errors: list[str] = []
        download = bool(picker.download_files)
        create_folder = self.settings.create_task_folder
        create_notes = self.settings.create_notes_file
        total = len(external_ids)
        picker.begin_bulk_progress(total)
        self._status_progress(f"Импорт: 0 из {total}…")
        try:
            for index, external_id in enumerate(external_ids, start=1):
                picker.update_bulk_progress(index - 1, total, external_id)
                self._status_progress(
                    f"Импорт: {index - 1} из {total} — {external_id}"
                )
                if picker.cancel_requested():
                    break
                try:
                    draft = self.source_host.get_item(
                        module_id,
                        external_id,
                        run_network=self._source_io(picker.cancel_requested),
                    )
                    task = self.source_host.create_task_from_draft(
                        project_id=project_id,
                        module_id=module_id,
                        draft=draft,
                        create_folder=create_folder,
                        create_notes_file=create_notes,
                        by_template=False,
                        download_files=False,
                        run_network=self._source_io(picker.cancel_requested),
                    )
                    if picker.cancel_requested() or self._shutdown_requested:
                        break
                    if download:
                        try:
                            self.source_host.download_task_files(  # type: ignore[union-attr]
                                task.id,
                                create_folder_if_missing=True,
                                run_network=self._source_io(picker.cancel_requested),
                            )
                        except SourceCancelled:
                            break
                        except Exception as exc:
                            logger.warning(
                                "Download after bulk import %s: %s", external_id, exc
                            )
                            errors.append(f"{external_id}: файлы — {exc}")
                    created += 1
                except SourceCancelled:
                    break
                except ServiceError as exc:
                    msg = str(exc)
                    if "уже импортирован" in msg.lower():
                        skipped += 1
                    else:
                        errors.append(f"{external_id}: {exc}")
                except SourceModuleError as exc:
                    errors.append(f"{external_id}: {exc}")
                except Exception as exc:
                    logger.exception("Bulk import failed for %s", external_id)
                    errors.append(f"{external_id}: {exc}")
                picker.update_bulk_progress(index, total, external_id)
                self._status_progress(f"Импорт: {index} из {total}")
        finally:
            picker.end_bulk_progress()

        lines = [f"Создано: {created}"]
        if skipped:
            lines.append(f"Пропущено (уже импортированы): {skipped}")
        if errors:
            lines.append(f"Ошибки: {len(errors)}")
            lines.extend(errors[:10])
            if len(errors) > 10:
                lines.append(f"…и ещё {len(errors) - 10}")
        QMessageBox.information(self, "Импорт", "\n".join(lines))
        picker.refresh_imported_marks()
        self.reload_current_tab()
        self._status_result(
            f"Импорт завершён: создано {created}"
            + (f", пропущено {skipped}" if skipped else "")
            + (f", ошибок {len(errors)}" if errors else "")
        )

    def _selected_source_task_ids(self) -> list[int]:
        ids: list[int] = []
        for task_id in self._active_task_ids():
            try:
                task = self.service.get_task(task_id)
            except ServiceError:
                continue
            if task.has_source:
                ids.append(task_id)
        return ids

    def open_task_by_number(self, text: str) -> None:
        """Open a related task by its number (selected text), or offer Import."""
        number = _first_number_token(text)
        if not number:
            return
        matches = self._find_tasks_by_number(number)
        if matches:
            self._reveal_or_pick(matches)
            return
        self._open_source_item_by_number(number)

    def _find_tasks_by_number(self, number: str) -> list[tuple[int, Task, Project]]:
        projects = self.service.list_projects()
        current_id = self.current_project_id()
        ordered = sorted(
            projects,
            key=lambda p: (0 if p.id == current_id else 1, p.id or 0),
        )
        matches: list[tuple[int, Task, Project]] = []
        for project in ordered:
            if project.id is None:
                continue
            task = self.service.repo.find_task_by_number(project.id, number)
            if task is not None and task.id is not None:
                matches.append((project.id, task, project))
        return matches

    def _reveal_or_pick(self, matches: list[tuple[int, Task, Project]]) -> None:
        if len(matches) == 1:
            self.reveal_task(matches[0][1].id)
            return
        items = [f"{project.name} — №{task.number}" for _pid, task, project in matches]
        choice, ok = QInputDialog.getItem(
            self,
            "Открыть заявку",
            "Найдено несколько заявок с этим номером:",
            items,
            0,
            False,
        )
        if not ok:
            return
        self.reveal_task(matches[items.index(choice)][1].id)

    def _open_source_item_by_number(self, number: str) -> None:
        if self.source_host is None:
            return
        from taskmanager.services.source_protocol import SourceCancelled, SourceModuleError

        modules = [
            loaded
            for loaded in self.source_host.enabled_modules()
            if loaded.config.module_id
        ]
        if not modules:
            self._source_number_not_found(number)
            return
        if len(modules) == 1:
            chosen = modules[0]
        else:
            labels = [_source_module_label(loaded) for loaded in modules]
            choice, ok = QInputDialog.getItem(
                self,
                "Где искать заявку?",
                "Где искать заявку?",
                labels,
                0,
                False,
            )
            if not ok:
                return
            chosen = modules[labels.index(choice)]
        module_id = chosen.config.module_id
        try:
            draft = self.source_host.get_item(
                module_id,
                number,
                run_network=self._source_io(),
            )
        except SourceCancelled:
            return
        except SourceModuleError:
            self._source_number_not_found(number)
            return
        self._preview_source_item(module_id, draft)

    def _source_number_not_found(self, number: str) -> None:
        QMessageBox.information(
            self, "Открыть заявку", f"Заявка «{number}» не найдена"
        )

    def _preview_source_item(self, module_id: str, draft) -> None:
        preview = _SourceItemPreviewDialog(draft, self)
        if preview.exec() != QDialog.DialogCode.Accepted:
            return
        project_id = self.current_project_id()
        if project_id is None:
            QMessageBox.information(self, "Уведомление", "Сначала создайте проект")
            return
        self._import_draft(module_id, draft, project_id)

    def _import_draft(self, module_id: str, draft, project_id: int) -> None:
        from taskmanager.services.source_protocol import SourceModuleError
        from taskmanager.ui.source_import_dialog import draft_to_dialog_kwargs

        kwargs = draft_to_dialog_kwargs(draft)
        dialog = TaskDialog(
            self.settings,
            self,
            folder_validator=self._make_create_folder_validator(project_id),
            source_linked=True,
            initial_source_status=(
                draft.source_status_label or draft.source_status_id or ""
            ),
            open_task=self.open_task_by_number,
            **kwargs,
        )
        self._bind_draft_images(dialog, project_id)
        if dialog.exec() != TaskDialog.DialogCode.Accepted:
            return
        try:
            reuse_folder = self._finalize_prepared_folder(project_id, dialog)
            task = self.source_host.create_task_from_draft(
                project_id=project_id,
                module_id=module_id,
                draft=draft,
                create_folder=dialog.create_folder,
                create_notes_file=dialog.create_notes_file,
                by_template=dialog.by_template and not reuse_folder,
                download_files=False,
                reuse_folder=reuse_folder,
                comment=dialog.comment,
                date_end=dialog.date_end,
                hidden=dialog.hidden,
                description=dialog.description,
                priority=dialog.priority,
                number=dialog.number,
                links=dialog.links,
                run_network=self._source_io(),
            )
        except Exception as exc:
            if not isinstance(exc, (ServiceError, SourceModuleError)):
                logger.exception("Import draft create failed")
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        self.reload_current_tab()
        if self._dropdown_mode and task.id is not None:
            self._open_task_tab(task.id)

    def _on_refresh_action(self) -> None:
        if self._dropdown_mode and self._active_task_id() is not None:
            self.refresh_selected_from_source()
        else:
            self.refresh_all_from_source()

    def refresh_selected_from_source(self) -> None:
        if self.source_host is None:
            QMessageBox.information(
                self, "Обновить из источника", "Модули источников недоступны"
            )
            return
        if self._show_archive:
            QMessageBox.information(
                self, "Уведомление", "В режиме архива нельзя обновлять заявки"
            )
            return
        if not self.source_host.enabled_modules():
            QMessageBox.information(
                self,
                "Обновить из источника",
                "Нет включённых модулей. Установите и включите модуль в Настройках.",
            )
            return
        if self._bulk_refresh_running:
            return
        queue = self._selected_source_task_ids()
        if not queue:
            QMessageBox.information(
                self,
                "Обновить из источника",
                "Нет выделенных заявок с источником",
            )
            return
        dialog = BulkRefreshConfirmDialog(
            len(queue),
            self,
            keep_priority=self.settings.keep_priority_on_source_refresh,
        )
        if dialog.exec() != BulkRefreshConfirmDialog.DialogCode.Accepted:
            return
        self._run_bulk_refresh(queue, download=dialog.download_files)

    def download_selected_source_files(self) -> None:
        from taskmanager.services.source_protocol import SourceCancelled

        if self.source_host is None:
            return
        task_ids = self._selected_source_task_ids()
        if not task_ids:
            QMessageBox.information(
                self, "Файлы", "Нет выделенных заявок с источником"
            )
            return
        downloaded: list[str] = []
        errors: list[str] = []
        task_count = 0
        for task_id in task_ids:
            task_count += 1
            logger.debug("UI: download source files task_id=%s", task_id)
            try:
                saved = self.source_host.download_task_files(
                    task_id,
                    create_folder_if_missing=True,
                    run_network=self._source_io(),
                )
            except SourceCancelled:
                return
            except Exception as exc:
                logger.warning("Download source files failed: %s", exc)
                number = "#" + str(task_id)
                try:
                    number = self.service.get_task(task_id).number
                except ServiceError:
                    pass
                errors.append(f"{number}: {exc}")
                continue
            downloaded.extend(saved)
        if errors:
            QMessageBox.warning(
                self, "Файлы", "Ошибки:\n" + "\n".join(errors[:10])
            )
            return
        if downloaded:
            if task_count == 1 and task_ids:
                detail = "\n" + "\n".join(downloaded)
            else:
                detail = ""
            QMessageBox.information(
                self,
                "Файлы",
                f"Скачано: {len(downloaded)} файлов по {task_count} заявкам"
                + detail,
            )
        else:
            QMessageBox.information(
                self, "Файлы", "Новых файлов нет (уже скачаны или список пуст)."
            )
        self.reload_current_tab()

    def _visible_source_tasks(self):
        table = self.current_table()
        if table is None:
            return []
        tasks = []
        seen: set[int] = set()
        for row in range(table.rowCount()):
            item = table.item(row, COL_NUMBER)
            if item is None:
                continue
            value = item.data(TASK_ID_ROLE)
            if value is None:
                continue
            task_id = int(value)
            if task_id in seen:
                continue
            seen.add(task_id)
            try:
                task = self.service.get_task(task_id)
            except ServiceError:
                continue
            if task.has_source:
                tasks.append(task)
        return tasks

    def _visible_source_task_count(self) -> int:
        return len(self._visible_source_tasks())

    def refresh_all_from_source(self) -> None:
        if self.source_host is None:
            QMessageBox.information(
                self, "Обновить из источника", "Модули источников недоступны"
            )
            return
        if self._show_archive:
            QMessageBox.information(
                self, "Уведомление", "В режиме архива нельзя обновлять заявки"
            )
            return
        if not self.source_host.enabled_modules():
            QMessageBox.information(
                self,
                "Обновить из источника",
                "Нет включённых модулей. Установите и включите модуль в Настройках.",
            )
            return
        if self._bulk_refresh_running:
            return
        tasks = self._visible_source_tasks()
        if not tasks:
            QMessageBox.information(
                self,
                "Обновить из источника",
                "Нет заявок с источником в текущей таблице",
            )
            return
        dialog = BulkRefreshConfirmDialog(
            len(tasks),
            self,
            keep_priority=self.settings.keep_priority_on_source_refresh,
        )
        if dialog.exec() != BulkRefreshConfirmDialog.DialogCode.Accepted:
            return
        queue = [
            int(task.id)
            for task in self._visible_source_tasks()
            if task.id is not None
        ]
        self._run_bulk_refresh(queue, download=dialog.download_files)

    def _cancel_bulk_refresh(self) -> None:
        self._bulk_refresh_cancel = True
        self._abort_source()

    def _module_catalog_dead(self, module_id: str) -> bool:
        from taskmanager.services.source_protocol import SourceCancelled

        if self.source_host is None or not module_id:
            return False
        try:
            self.source_host.refresh_catalogs(
                module_ids=[module_id],
                run_network=self._source_io(),
            )
        except SourceCancelled:
            raise
        except Exception:
            logger.warning("catalog probe failed module=%s", module_id, exc_info=True)
            return False
        return bool(self.source_host.catalog_error(module_id))

    def _run_bulk_refresh(self, queue: list[int], *, download: bool) -> None:
        from taskmanager.services.source_protocol import SourceCancelled

        if self.source_host is None or self._bulk_refresh_running:
            return
        total = len(queue)
        if total == 0:
            return
        self._bulk_refresh_running = True
        self._bulk_refresh_cancel = False
        self._sync_mode_actions()
        self._bulk_refresh_progress.setRange(0, total)
        self._bulk_refresh_progress.setValue(0)
        self._bulk_refresh_label.setText(f"Обновление: 0 из {total}")
        self._bulk_refresh_panel.show()
        QApplication.processEvents()

        updated = 0
        errors: list[str] = []
        module_skips: list[str] = []
        dead_modules: set[str] = set()
        cancelled = False
        skipped = 0
        updated_ids: list[int] = []
        try:
            for index, task_id in enumerate(queue, start=1):
                QApplication.processEvents()
                if self._bulk_refresh_cancel:
                    cancelled = True
                    break
                try:
                    task = self.service.get_task(task_id)
                except ServiceError as exc:
                    errors.append(f"#{task_id}: {exc}")
                    self._bulk_refresh_progress.setValue(index)
                    continue
                module_id = task.source_module_id or ""
                if module_id in dead_modules:
                    self._bulk_refresh_progress.setValue(index)
                    continue
                number = task.number
                self._bulk_refresh_label.setText(
                    f"Обновление: {index} из {total} — {number}"
                )
                self._bulk_refresh_progress.setValue(index - 1)
                QApplication.processEvents()
                if self._bulk_refresh_cancel:
                    cancelled = True
                    break
                if not self._confirm_overwrite_tab(task_id):
                    skipped += 1
                    self._bulk_refresh_progress.setValue(index)
                    continue
                try:
                    self.source_host.refresh_task_from_source(
                        task_id,
                        run_network=self._source_io(),
                    )
                except SourceCancelled:
                    cancelled = True
                    break
                except ServiceError as exc:
                    logger.warning("Bulk refresh failed task_id=%s: %s", task_id, exc)
                    errors.append(f"{number}: {exc}")
                    self._bulk_refresh_progress.setValue(index)
                    continue
                except Exception as exc:
                    logger.warning("Bulk refresh failed task_id=%s: %s", task_id, exc)
                    try:
                        catalog_dead = self._module_catalog_dead(module_id)
                    except SourceCancelled:
                        cancelled = True
                        break
                    if catalog_dead:
                        dead_modules.add(module_id)
                        label = task.source_label or module_id or "—"
                        module_skips.append(
                            f"Модуль «{label}»: каталог недоступен — "
                            "остальные заявки пропущены"
                        )
                    else:
                        errors.append(f"{number}: {exc}")
                    self._bulk_refresh_progress.setValue(index)
                    continue
                if self._bulk_refresh_cancel or self._shutdown_requested:
                    cancelled = True
                    break
                if download:
                    try:
                        self.source_host.download_task_files(
                            task_id,
                            create_folder_if_missing=True,
                            run_network=self._source_io(),
                        )
                    except SourceCancelled:
                        cancelled = True
                        break
                    except ServiceError as exc:
                        logger.warning(
                            "Bulk download failed task_id=%s: %s", task_id, exc
                        )
                        errors.append(f"{number}: файлы — {exc}")
                    except Exception as exc:
                        logger.warning(
                            "Bulk download failed task_id=%s: %s", task_id, exc
                        )
                        try:
                            catalog_dead = self._module_catalog_dead(module_id)
                        except SourceCancelled:
                            cancelled = True
                            break
                        if catalog_dead:
                            dead_modules.add(module_id)
                            label = task.source_label or module_id or "—"
                            module_skips.append(
                                f"Модуль «{label}»: каталог недоступен — "
                                "остальные заявки пропущены"
                            )
                        else:
                            errors.append(f"{number}: файлы — {exc}")
                updated += 1
                updated_ids.append(task_id)
                self._bulk_refresh_progress.setValue(index)
        finally:
            shutting_down = self._shutdown_requested
            self._bulk_refresh_running = False
            self._bulk_refresh_cancel = False
            lines = [f"Обновлено: {updated}"]
            if skipped:
                lines.append(f"Пропущено (несохранённые изменения): {skipped}")
            if errors:
                lines.append(f"Ошибки: {len(errors)}")
                lines.extend(errors[:10])
                if len(errors) > 10:
                    lines.append(f"и ещё {len(errors) - 10}")
            lines.extend(module_skips)
            if cancelled:
                lines.append("Отменено")
            self._bulk_refresh_panel.hide()
            self._sync_mode_actions()
            if shutting_down:
                return
            QMessageBox.information(self, "Обновить из источника", "\n".join(lines))
            self.reload_current_tab()
            for task_id in updated_ids:
                self._refresh_task_tab(task_id)
            self._status_result(
                f"Обновление завершено: обновлено {updated}"
                + (f", ошибок {len(errors)}" if errors else "")
                + (", отменено" if cancelled else "")
            )

    def _make_create_folder_validator(self, project_id: int):
        def validate(dialog: TaskDialog) -> str | None:
            prepared = (dialog.prepared_image_number or "").strip()
            if prepared and prepared == dialog.number.strip():
                if dialog.by_template:
                    return (
                        "Нельзя создать из шаблона: папка уже создана для изображения"
                    )
                return None
            need_folder = (
                dialog.create_folder or dialog.by_template or dialog.create_notes_file
            )
            try:
                self.service.validate_create_folder(
                    project_id,
                    dialog.number,
                    create_folder=need_folder,
                    by_template=dialog.by_template,
                )
            except ServiceError as exc:
                return str(exc)
            return None

        return validate

    def edit_selected_task(self) -> None:
        if self._show_archive:
            QMessageBox.information(
                self, "Уведомление", "Архивные заявки нельзя редактировать — сначала верните"
            )
            return
        task_id = self._require_single_task_id()
        if task_id is None:
            return
        self._edit_task(task_id)

    def _edit_task(self, task_id: int) -> None:
        try:
            task = self.service.get_task(task_id)
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return

        def validate(dialog: TaskDialog) -> str | None:
            try:
                self.service.validate_update_folder(task_id, dialog.number)
            except ServiceError as exc:
                return str(exc)
            return None

        reminder_rows = [
            (series.id, format_reminder_series(series))
            for series in self.service.list_reminders(task_id)
            if series.id is not None
        ]

        def on_delete_reminder(reminder_id: int) -> bool:
            try:
                self.service.delete_reminder(reminder_id)
            except ServiceError as exc:
                QMessageBox.warning(self, "Ошибка", str(exc))
                return False
            if self._reminders_window is not None:
                self._reminders_window.reload()
            return True

        def on_reminders_changed() -> None:
            if self._reminders_window is not None:
                self._reminders_window.reload()

        dialog = TaskDialog(
            self.settings,
            self,
            task=task,
            title="Изменить заявку",
            allow_template=False,
            folder_validator=validate,
            reminder_rows=reminder_rows,
            on_delete_reminder=on_delete_reminder,
            reminder_service=self.service,
            on_reminders_changed=on_reminders_changed,
            source_files_dir=(
                source_files_dir(self.service.task_folder_path(task_id))
                if task.has_folder
                else None
            ),
            history_rows=(
                self.service.repo.list_history(task_id)
                if task.has_source
                else None
            ),
            open_task=self.open_task_by_number,
        )
        dialog.set_images_dir_provider(
            lambda: self._ensure_task_images_dir(task_id),
            lambda: self._locate_task_images_dir(task_id),
        )
        if dialog.exec() != TaskDialog.DialogCode.Accepted:
            return
        try:
            description = self._html_with_inline_images(task_id, dialog.description)
            comment = self._html_with_inline_images(task_id, dialog.comment)
            self.service.update_task(
                task_id,
                UpdateTaskRequest(
                    number=dialog.number,
                    description=description,
                    comment=comment,
                    date_end=dialog.date_end,
                    clear_date_end=dialog.date_end is None,
                    priority=dialog.priority,
                    hidden=dialog.hidden,
                    links=dialog.links,
                    workflow_status=(
                        None if task.has_source else dialog.workflow_status
                    ),
                ),
            )
        except ServiceError as exc:
            logger.debug("Update task failed: %s", exc)
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        logger.debug("UI: task updated id=%s number=%r", task_id, dialog.number)
        self.reload_current_tab()
        self._refresh_task_tab(task_id)

    def _open_task_tab(self, task_id: int) -> None:
        """Open (or focus) the detail tab for a task in dropdown mode."""
        for i in range(1, self.tabs.count()):
            if self.tabs.tabBar().tabData(i) == task_id:
                self.tabs.setCurrentIndex(i)
                return
        try:
            task = self.service.get_task(task_id)
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        widget = _TaskDetailTab(
            task,
            self.service,
            self.settings,
            save_field=self._save_non_modal_editor,
            open_task=self.open_task_by_number,
            on_dirty_changed=lambda dirty: self._set_task_tab_dirty(task_id, dirty),
            open_link=self._open_link,
            on_events_changed=self._reload_open_reminders,
            on_number_copied=lambda: self._status_result("Номер скопирован"),
        )
        index = self.tabs.addTab(widget, self._task_tab_label(task))
        self.tabs.tabBar().setTabData(index, task_id)
        self.tabs.setCurrentIndex(index)
        self._sync_mode_actions()

    def _open_selected_in_tabs(self) -> None:
        """Open a tab for every selected task (dropdown mode)."""
        for task_id in self.selected_task_ids():
            self._open_task_tab(task_id)

    def _refresh_task_tab(self, task_id: int) -> None:
        """Rebuild a task's detail tab in place after an edit."""
        for i in range(1, self.tabs.count()):
            if self.tabs.tabBar().tabData(i) != task_id:
                continue
            try:
                task = self.service.get_task(task_id)
            except ServiceError:
                return
            current = self.tabs.currentIndex() == i
            old_widget = self.tabs.widget(i)
            widget = _TaskDetailTab(
                task,
                self.service,
                self.settings,
                save_field=self._save_non_modal_editor,
                open_task=self.open_task_by_number,
                on_dirty_changed=lambda dirty: self._set_task_tab_dirty(task_id, dirty),
                open_link=self._open_link,
                on_events_changed=self._reload_open_reminders,
                on_number_copied=lambda: self._status_result("Номер скопирован"),
            )
            self.tabs.removeTab(i)
            if old_widget is not None:
                old_widget.deleteLater()
            self.tabs.insertTab(i, widget, self._task_tab_label(task))
            self.tabs.tabBar().setTabData(i, task_id)
            if current:
                self.tabs.setCurrentIndex(i)
            return

    def _task_tab_label(self, task: Task) -> str:
        label = f"№{task.number}"
        project_id = task.project_id
        if project_id is not None and project_id != self.current_project_id():
            name = self._project_name(project_id)
            if name:
                label += f" · {name}"
        return label

    def _project_name(self, project_id: int) -> str:
        project = next(
            (p for p in self.service.list_projects() if p.id == project_id), None
        )
        return project.name if project is not None else ""

    def _set_task_tab_dirty(self, task_id: int, dirty: bool) -> None:
        index = self._find_task_tab_index(task_id)
        if index < 0:
            return
        text = self.tabs.tabText(index)
        base = text[:-2] if text.endswith(" *") else text
        self.tabs.setTabText(index, base + (" *" if dirty else ""))

    def _refresh_task_tab_labels(self) -> None:
        """Recompute task tab titles after the current project changes."""
        for i in range(1, self.tabs.count()):
            data = self.tabs.tabBar().tabData(i)
            if data is None:
                continue
            try:
                task = self.service.get_task(int(data))
            except ServiceError:
                continue
            dirty = self.tabs.tabText(i).endswith(" *")
            self.tabs.setTabText(
                i, self._task_tab_label(task) + (" *" if dirty else "")
            )

    def _find_task_tab_index(self, task_id: int) -> int:
        for i in range(1, self.tabs.count()):
            if self.tabs.tabBar().tabData(i) == task_id:
                return i
        return -1

    def _close_task_tab_by_id(self, task_id: int, *, force: bool = False) -> None:
        index = self._find_task_tab_index(task_id)
        if index >= 0:
            self._on_task_tab_close_requested(index, force=force)

    def _ask_save_discard_or_cancel(self) -> str:
        box = QMessageBox(self)
        box.setWindowTitle("Несохранённые изменения")
        box.setText("Сохранить изменения перед закрытием вкладки?")
        save_btn = box.addButton("Сохранить", QMessageBox.ButtonRole.AcceptRole)
        discard_btn = box.addButton(
            "Не сохранять", QMessageBox.ButtonRole.DestructiveRole
        )
        cancel_btn = box.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save_btn:
            return "save"
        if clicked is discard_btn:
            return "discard"
        return "cancel"

    def _confirm_overwrite_tab(self, task_id: int) -> bool:
        index = self._find_task_tab_index(task_id)
        if index < 0:
            return True
        widget = self.tabs.widget(index)
        if not isinstance(widget, _TaskDetailTab) or not widget.is_dirty():
            return True
        box = QMessageBox(self)
        box.setWindowTitle("Несохранённые изменения")
        box.setText("В заявке есть несохранённые изменения. Обновление перезапишет их.")
        cont_btn = box.addButton(
            "Продолжить (отбросить)", QMessageBox.ButtonRole.DestructiveRole
        )
        cancel_btn = box.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel_btn)
        box.exec()
        return box.clickedButton() is cont_btn

    def archive_selected_task(self) -> None:
        task_ids = self._active_task_ids()
        if not task_ids:
            QMessageBox.information(self, "Уведомление", "Выберите заявку")
            return
        if len(task_ids) == 1:
            prompt = (
                "Перед переносом закройте файлы заявки (если есть папка). Продолжить?"
            )
        else:
            prompt = (
                f"Перед переносом закройте файлы {len(task_ids)} заявок "
                "(если есть папки). Продолжить?"
            )
        answer = QMessageBox.question(self, "Архив", prompt)
        if answer != QMessageBox.StandardButton.Yes:
            return
        errors: list[str] = []
        archived = 0
        for task_id in task_ids:
            try:
                self.service.archive_task(task_id)
                archived += 1
            except ServiceError as exc:
                logger.debug("Archive task failed id=%s: %s", task_id, exc)
                errors.append(f"{self._task_number_for_error(task_id)}: {exc}")
        logger.debug(
            "UI: tasks archived count=%s errors=%s", archived, len(errors)
        )
        self.reload_current_tab()
        for task_id in task_ids:
            self._close_task_tab_by_id(task_id, force=True)
        if errors:
            QMessageBox.warning(
                self,
                "Ошибка",
                "Не удалось заархивировать часть заявок:\n" + "\n".join(errors[:10]),
            )
        elif archived:
            self._status_result(
                "Заявка в архиве"
                if archived == 1
                else f"В архиве заявок: {archived}"
            )

    def restore_selected_task(self) -> None:
        task_ids = self._active_task_ids()
        if not task_ids:
            QMessageBox.information(self, "Уведомление", "Выберите заявку")
            return
        errors: list[str] = []
        restored = 0
        for task_id in task_ids:
            try:
                self.service.restore_task(task_id)
                restored += 1
            except ServiceError as exc:
                logger.debug("Restore task failed id=%s: %s", task_id, exc)
                errors.append(f"{self._task_number_for_error(task_id)}: {exc}")
        logger.debug(
            "UI: tasks restored count=%s errors=%s", restored, len(errors)
        )
        self.reload_current_tab()
        if errors:
            QMessageBox.warning(
                self,
                "Ошибка",
                "Не удалось вернуть часть заявок:\n" + "\n".join(errors[:10]),
            )
        elif restored:
            self._status_result(
                "Заявка возвращена"
                if restored == 1
                else f"Возвращено заявок: {restored}"
            )

    def hide_selected_tasks(self) -> None:
        self._set_hidden_on_selection(True)

    def unhide_selected_tasks(self) -> None:
        self._set_hidden_on_selection(False)

    def _set_hidden_on_selection(self, hidden: bool) -> None:
        if self._show_archive:
            return
        task_ids = self._active_task_ids()
        if not task_ids:
            QMessageBox.information(self, "Уведомление", "Выберите заявку")
            return
        errors: list[str] = []
        changed = 0
        for task_id in task_ids:
            try:
                self.service.update_task(
                    task_id, UpdateTaskRequest(hidden=hidden)
                )
                changed += 1
            except ServiceError as exc:
                errors.append(f"{self._task_number_for_error(task_id)}: {exc}")
        self.reload_current_tab()
        if hidden:
            for task_id in task_ids:
                self._close_task_tab_by_id(task_id, force=True)
        if errors:
            title = "Скрыть" if hidden else "Показать"
            QMessageBox.warning(
                self,
                title,
                "Не удалось изменить часть заявок:\n" + "\n".join(errors[:10]),
            )
        elif changed:
            if hidden:
                msg = (
                    "Заявка скрыта"
                    if changed == 1
                    else f"Скрыто заявок: {changed}"
                )
            else:
                msg = (
                    "Заявка показана"
                    if changed == 1
                    else f"Показано заявок: {changed}"
                )
            self._status_result(msg)

    def delete_selected_task(self) -> None:
        if self._show_archive:
            QMessageBox.information(
                self,
                "Уведомление",
                "В режиме архива удаление недоступно — сначала верните заявку",
            )
            return
        task_ids = self._active_task_ids()
        if not task_ids:
            QMessageBox.information(self, "Уведомление", "Выберите заявку")
            return
        if len(task_ids) == 1:
            prompt = "Удалить заявку и её папку (если есть)? Действие необратимо."
        else:
            prompt = (
                f"Удалить {len(task_ids)} заявок и их папки (если есть)? "
                "Действие необратимо."
            )
        answer = QMessageBox.question(self, "Удаление", prompt)
        if answer != QMessageBox.StandardButton.Yes:
            return
        errors: list[str] = []
        deleted = 0
        for task_id in task_ids:
            try:
                self.service.delete_task(task_id)
                deleted += 1
            except ServiceError as exc:
                logger.debug("Delete task failed id=%s: %s", task_id, exc)
                errors.append(f"{self._task_number_for_error(task_id)}: {exc}")
        logger.debug("UI: tasks deleted count=%s errors=%s", deleted, len(errors))
        self.reload_current_tab()
        for task_id in task_ids:
            self._close_task_tab_by_id(task_id, force=True)
        if errors:
            QMessageBox.warning(
                self,
                "Ошибка",
                "Не удалось удалить часть заявок:\n" + "\n".join(errors[:10]),
            )
        elif deleted:
            self._status_result(
                "Заявка удалена" if deleted == 1 else f"Удалено заявок: {deleted}"
            )

    def open_selected_folder(self) -> None:
        task_id = self._require_single_task_id()
        if task_id is None:
            return
        try:
            path = self.service.open_task_folder(task_id)
            open_target(str(path))
        except (ServiceError, PlatformOpenError) as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
        else:
            self.reload_current_tab()

    def copy_selected_task_number(self) -> None:
        task_id = self._require_single_task_id()
        if task_id is None:
            return
        try:
            task = self.service.get_task(task_id)
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        QApplication.clipboard().setText(task.number)
        self._status_result("Номер скопирован")

    def export_excel(self) -> None:
        projects = self.service.list_projects()
        if not projects:
            QMessageBox.information(self, "Уведомление", "Нет проектов для экспорта")
            return
        archive_months_by_project: dict[int, list[str]] = {}
        for project in projects:
            if project.id is None:
                continue
            archive_months_by_project[int(project.id)] = (
                self.service.repo.list_archive_months(int(project.id))
            )
        dialog = ExcelExportDialog(
            projects,
            self,
            archive_months_by_project=archive_months_by_project,
        )
        if dialog.exec() != ExcelExportDialog.DialogCode.Accepted:
            return
        dest, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить Excel",
            str(Path.home() / "tasks.xlsx"),
            "Excel (*.xlsx)",
        )
        if not dest:
            return
        if not dest.lower().endswith(".xlsx"):
            dest += ".xlsx"
        try:
            path = export_tasks_to_excel(
                self.service,
                Path(dest),
                project_ids=dialog.selected_project_ids,
                include_hidden=dialog.include_hidden,
                include_archived=dialog.include_archived,
                archive_months_by_project=dialog.selected_archive_months,
            )
        except ExcelExportError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        self._status_result(f"Экспорт сохранён: {path}")
        QMessageBox.information(self, "Excel", f"Файл сохранён:\n{path}")

    def open_settings(self) -> None:
        dialog = SettingsDialog(
            self.settings,
            self.settings_store,
            self,
            on_check_updates=self.start_update_check,
            source_host=self.source_host,
        )
        self._update_ui = dialog
        dialog.cancel_update_requested.connect(self._cancel_update_download)
        dialog.install_update_requested.connect(self._restart_with_update)
        dialog.finished.connect(self._on_settings_finished)
        if dialog.exec() != SettingsDialog.DialogCode.Accepted:
            return
        self.settings = dialog.settings
        self.service.settings = self.settings
        self.service.fs.settings = self.settings
        if self.source_host is not None:
            self.source_host.settings = self.settings
            self.source_host.reload()
        setup_logging(debug=self.settings.debug_logging)
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_stylesheet(app, self.settings.theme_mode)
        logger.debug(
            "Settings saved (debug_logging=%s theme=%s)",
            self.settings.debug_logging,
            self.settings.theme_mode,
        )
        self._rebuild_color_palette()
        self._build_shortcuts()
        self._sync_tray_visibility()
        self.reload_projects()

    def _on_settings_finished(self, _result: int = 0) -> None:
        dialog = self._update_ui
        self._update_ui = None
        if dialog is not None and (
            self._update_busy or self._pending_update_path is not None
        ):
            self._mirror_update_panel(dialog, self)
            self._update_panel.show()

    def _mirror_update_panel(self, src: QWidget, dest: QWidget) -> None:
        dest._update_label.setText(src._update_label.text())
        dest._update_progress.setRange(
            src._update_progress.minimum(), src._update_progress.maximum()
        )
        dest._update_progress.setValue(src._update_progress.value())
        dest._update_progress.setVisible(src._update_progress.isVisible())
        dest._update_cancel_btn.setVisible(src._update_cancel_btn.isVisible())
        dest._update_cancel_btn.setEnabled(src._update_cancel_btn.isEnabled())
        dest._update_restart_btn.setVisible(src._update_restart_btn.isVisible())
        dest._update_panel.show()

    def _update_parent(self) -> QWidget:
        host = self._update_ui
        if host is not None and host.isVisible():
            return host
        return self

    def _update_host(self) -> QWidget:
        if self._update_quiet:
            return self
        host = self._update_ui
        if host is not None and host.isVisible():
            return host
        return self

    def run_startup_update_checks(self) -> None:
        self._show_whats_new_if_needed()
        if self.settings.check_updates_on_startup:
            self.start_update_check(
                quiet=True, on_finished=self._run_startup_module_update_check
            )
            return
        self._run_startup_module_update_check()

    def _show_whats_new_if_needed(self) -> None:
        from taskmanager.ui.whats_new_dialog import show_whats_new

        show_whats_new(self, self.settings, self.settings_store)

    def _run_startup_module_update_check(self) -> None:
        if self._skip_module_updates_this_session:
            return
        if not self.settings.check_module_updates_on_startup:
            return
        self.start_module_update_check(quiet=True)

    def should_skip_module_updates(self) -> bool:
        return (
            self._skip_module_updates_this_session
            or self._update_busy
            or self._pending_update_path is not None
        )

    def start_module_update_check(self, *, quiet: bool = False) -> None:
        if self.should_skip_module_updates():
            return
        if self.source_host is None:
            return
        modules = self.source_host.enabled_modules_with_github()
        if not modules:
            return
        logger.debug("Starting module update check quiet=%s count=%s", quiet, len(modules))
        self._update_busy = True
        self._update_quiet = quiet
        self._show_update_checking_ui("Проверка обновлений модулей…")
        host = self._update_host()
        host._update_cancel_btn.show()
        host._update_cancel_btn.setEnabled(True)
        thread = QThread()
        worker = ModuleUpdateCheckWorker(modules)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.succeeded.connect(self._on_module_update_check_succeeded)
        worker.failed.connect(self._on_module_update_check_failed)
        self._quit_with_worker(thread, worker.succeeded, worker.failed, worker.cancelled)
        worker.cancelled.connect(self._on_module_update_cancelled)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_update_thread_finished)
        self._update_thread = thread
        self._update_worker = worker
        thread.start()

    def _on_module_update_check_succeeded(self, offers: object) -> None:
        assert isinstance(offers, list)
        if not offers:
            self._update_busy = False
            self._hide_update_panel()
            self._update_quiet = False
            return
        lines = []
        for offer in offers:
            assert isinstance(offer, ModuleUpdateOffer)
            name = offer.config.display_name or offer.config.module_id or offer.config.github_repo
            current = offer.config.installed_version or "—"
            lines.append(f"• {name}: {current} → {offer.release.version}")
        answer = QMessageBox.question(
            self._update_parent(),
            "Обновления модулей",
            "Доступны обновления модулей:\n"
            + "\n".join(lines)
            + "\n\nСкачать?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            self._update_busy = False
            self._hide_update_panel()
            self._update_quiet = False
            return
        self._start_module_update_download(offers)

    def _on_module_update_check_failed(self, message: str) -> None:
        logger.error("Module update check failed: %s", message)
        quiet = self._update_quiet
        self._update_busy = False
        self._hide_update_panel()
        self._update_quiet = False
        if quiet:
            return
        self._status_result(f"Ошибка обновления модулей: {message}")
        QMessageBox.warning(
            self._update_parent(),
            "Обновления модулей",
            f"Ошибка обновления модулей: {message}",
        )

    def _start_module_update_download(self, offers: list[ModuleUpdateOffer]) -> None:
        host = self._update_host()
        host._update_panel.show()
        host._update_restart_btn.hide()
        host._update_cancel_btn.show()
        host._update_cancel_btn.setEnabled(True)
        host._update_progress.show()
        host._update_progress.setRange(0, 0)
        host._update_label.setText("Загрузка модулей…")
        self._status_progress("Загрузка модулей…")
        thread = QThread()
        worker = ModuleUpdateDownloadWorker(offers)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_module_update_progress)
        worker.succeeded.connect(self._on_module_update_download_succeeded)
        worker.failed.connect(self._on_module_update_download_failed)
        self._quit_with_worker(thread, worker.succeeded, worker.failed, worker.cancelled)
        worker.cancelled.connect(self._on_module_update_cancelled)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_update_thread_finished)
        self._update_thread = thread
        self._update_worker = worker
        thread.start()

    def _on_module_update_cancelled(self) -> None:
        self._update_busy = False
        self._hide_update_panel()
        self._update_quiet = False
        if not self._shutdown_requested:
            self._status_result("Загрузка отменена")

    def _on_module_update_progress(self, label: str, index: int, total: int) -> None:
        host = self._update_host()
        host._update_label.setText(f"{label} ({index}/{total})")
        if total > 0:
            host._update_progress.setRange(0, total)
            host._update_progress.setValue(index - 1)

    def _on_module_update_download_succeeded(self, payloads: object) -> None:
        assert isinstance(payloads, list)
        errors: list[str] = []
        installed = 0
        if self.source_host is None:
            self._update_busy = False
            self._hide_update_panel()
            self._update_quiet = False
            return
        for item in payloads:
            offer, data = item
            assert isinstance(offer, ModuleUpdateOffer)
            assert isinstance(data, (bytes, bytearray))
            try:
                self.source_host.install_zip_bytes(
                    bytes(data),
                    github_repo=offer.config.github_repo,
                    module_id=offer.config.module_id or None,
                    enabled=True,
                    asset_name=offer.asset.name,
                )
                installed += 1
            except Exception as exc:  # noqa: BLE001
                logger.exception("Failed to install module zip")
                name = offer.config.display_name or offer.config.module_id
                errors.append(f"{name}: {exc}")
        self._update_busy = False
        self._hide_update_panel()
        self._update_quiet = False
        if errors:
            QMessageBox.warning(
                self._update_parent(),
                "Обновления модулей",
                "Не все модули установлены:\n" + "\n".join(errors),
            )
            return
        self._status_result(f"Обновлено модулей: {installed}")

    def _on_module_update_download_failed(self, message: str) -> None:
        self._update_busy = False
        self._hide_update_panel()
        self._update_quiet = False
        logger.error("Module update download failed: %s", message)
        self._status_result(f"Ошибка загрузки модулей: {message}")
        QMessageBox.warning(
            self._update_parent(),
            "Обновления модулей",
            f"Ошибка загрузки модулей: {message}",
        )

    def start_update_check(self, *, quiet: bool = False, on_finished=None) -> None:
        if self._update_busy:
            if not quiet:
                QMessageBox.information(
                    self._update_parent(),
                    "Обновления",
                    "Обновление уже выполняется…",
                )
                self._status_result("Обновление уже выполняется…")
            if on_finished is not None:
                on_finished()
            return
        logger.debug("Starting update check quiet=%s", quiet)
        self._update_busy = True
        self._update_quiet = quiet
        self._on_update_check_done = on_finished
        self._show_update_checking_ui("Проверка обновлений…")
        thread = QThread()
        worker = UpdateCheckWorker()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.succeeded.connect(self._on_update_check_succeeded)
        worker.failed.connect(self._on_update_check_failed)
        self._quit_with_worker(thread, worker.succeeded, worker.failed)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_update_thread_finished)
        self._update_thread = thread
        self._update_worker = worker
        thread.start()

    def _finish_update_check(self) -> None:
        self._update_busy = False
        self._hide_update_panel()
        callback = self._on_update_check_done
        self._on_update_check_done = None
        self._update_quiet = False
        if callback is not None:
            callback()

    def _on_update_check_succeeded(self, release: object) -> None:
        assert isinstance(release, LatestRelease)
        current = get_version()
        updater = UpdateService()
        logger.info(
            "Update check: current=%s remote=%s (tag=%s)",
            current,
            release.version,
            release.tag,
        )
        if not updater.is_newer(release.tag, current):
            msg = (
                f"Установлена актуальная версия ({current}; remote {release.version})"
            )
            logger.info(
                "Already up to date: current=%s remote=%s",
                current,
                release.version,
            )
            quiet = self._update_quiet
            self._finish_update_check()
            if not quiet:
                self._status_result(msg)
                QMessageBox.information(self._update_parent(), "Обновления", msg)
            return

        asset_name = asset_name_for_platform()
        asset = updater.find_asset(release, asset_name)
        if asset is None:
            msg = f"В релизе {release.tag} нет файла «{asset_name}»."
            logger.error(msg)
            quiet = self._update_quiet
            self._finish_update_check()
            if not quiet:
                self._status_result(msg)
                QMessageBox.warning(self._update_parent(), "Обновления", msg)
            return

        answer = QMessageBox.question(
            self._update_parent(),
            "Обновления",
            f"Доступна версия {release.version} (сейчас {current}).\n"
            f"Скачать «{asset.name}»?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            self._status_result("Загрузка обновления не начата")
            self._finish_update_check()
            return

        self._skip_module_updates_this_session = True
        self._on_update_check_done = None
        self._update_quiet = False
        dest = staged_update_path()
        self._start_update_download(asset, dest)

    def _on_update_check_failed(self, message: str) -> None:
        logger.error("Update check failed: %s", message)
        quiet = self._update_quiet
        self._finish_update_check()
        if quiet:
            return
        self._status_result(f"Ошибка обновления: {message}")
        QMessageBox.warning(
            self._update_parent(),
            "Обновления",
            f"Ошибка обновления: {message}",
        )

    def _start_update_download(self, asset, dest: Path) -> None:
        self._pending_update_path = None
        host = self._update_host()
        host._update_panel.show()
        host._update_restart_btn.hide()
        host._update_cancel_btn.show()
        host._update_progress.show()
        host._update_label.setText(f"Загрузка «{asset.name}»…")
        host._update_progress.setRange(0, 0)
        host._update_progress.setValue(0)
        host._update_cancel_btn.setEnabled(True)
        self._status_progress("Загрузка обновления…")

        thread = QThread()
        worker = UpdateDownloadWorker(asset, dest)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_update_progress)
        worker.succeeded.connect(self._on_update_download_succeeded)
        worker.failed.connect(self._on_update_download_failed)
        worker.cancelled.connect(self._on_update_download_cancelled)
        self._quit_with_worker(
            thread, worker.succeeded, worker.failed, worker.cancelled
        )
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_update_thread_finished)
        self._update_thread = thread
        self._update_worker = worker
        self._download_worker = worker
        thread.start()

    def _on_update_progress(
        self, bytes_done: int, total: object, speed: float
    ) -> None:
        host = self._update_host()
        total_int = int(total) if isinstance(total, int) and total > 0 else None
        if total_int:
            host._update_progress.setRange(0, 100)
            host._update_progress.setValue(
                min(100, int(bytes_done * 100 / total_int))
            )
            pct = bytes_done * 100 / total_int
            host._update_label.setText(
                f"Загрузка… {pct:.0f}% · {_format_speed(speed)}"
            )
        else:
            host._update_progress.setRange(0, 0)
            host._update_label.setText(
                f"Загрузка… {_format_bytes(bytes_done)} · {_format_speed(speed)}"
            )

    def _on_update_download_succeeded(self, path: object) -> None:
        assert isinstance(path, Path)
        self._download_worker = None
        self._update_busy = False
        self._pending_update_path = path
        host = self._update_host()
        host._update_progress.hide()
        host._update_cancel_btn.hide()
        host._update_panel.show()
        if is_frozen():
            banner = (
                "Обновление готово. «Установить и закрыть» — после закрытия "
                "файл заменят; затем запустите приложение снова вручную."
            )
            host._update_label.setText(banner)
            self._status_result(f"Обновление готово: {path}")
            host._update_restart_btn.show()
        else:
            msg = "Загрузка обновления завершена"
            host._update_label.setText(msg)
            self._status_result(f"{msg}: {path}")
            host._update_restart_btn.hide()
            QMessageBox.information(
                self._update_parent(),
                "Обновления",
                f"Файл сохранён:\n{path}\n\n"
                "В режиме разработки замените исполняемый файл вручную "
                "и перезапустите приложение.",
            )
        logger.info("Update download finished: %s", path)

    def _restart_with_update(self) -> None:
        if self._pending_update_path is None or not self._pending_update_path.is_file():
            QMessageBox.warning(
                self._update_parent(), "Обновления", "Файл обновления не найден"
            )
            return
        if not is_frozen():
            QMessageBox.information(
                self._update_parent(),
                "Обновления",
                "Автозамена доступна только в собранном приложении.",
            )
            return
        target = current_executable()
        try:
            helper = write_restart_helper(
                new_path=self._pending_update_path,
                target_path=target,
                pid=os.getpid(),
            )
            launch_restart_helper(helper)
        except OSError as exc:
            QMessageBox.warning(
                self._update_parent(),
                "Обновления",
                f"Не удалось запустить helper:\n{exc}",
            )
            return
        logger.info("Install-and-close via helper %s (no relaunch)", helper)
        QApplication.instance().quit()

    def _on_update_download_failed(self, message: str) -> None:
        self._hide_update_panel()
        self._download_worker = None
        self._update_busy = False
        logger.error("Update download failed: %s", message)
        self._status_result(f"Ошибка загрузки: {message}")
        QMessageBox.warning(
            self._update_parent(), "Обновления", f"Ошибка загрузки: {message}"
        )

    def _on_update_download_cancelled(self) -> None:
        self._hide_update_panel()
        self._download_worker = None
        self._update_busy = False
        self._status_result("Загрузка отменена")

    def _cancel_update_download(self) -> None:
        host = self._update_host()
        worker = self._download_worker or self._update_worker
        if worker is not None and hasattr(worker, "request_cancel"):
            host._update_cancel_btn.setEnabled(False)
            host._update_label.setText("Отмена…")
            worker.request_cancel()

    def _quit_with_worker(self, thread: QThread, *signals) -> None:
        """Stop the thread from the worker thread so close can wait without a deadlock."""
        for signal in signals:
            signal.connect(thread.quit, Qt.ConnectionType.DirectConnection)

    def _abort_update_worker(self) -> None:
        worker = self._download_worker or self._update_worker
        if worker is not None and hasattr(worker, "request_cancel"):
            worker.request_cancel()

    def _wait_update_thread(self) -> bool:
        """Block until QThread::finish has returned.

        ``isRunning()`` is already false while finish() is still destroying the
        worker. Deleting the QThread in that window crashes in QObject.
        """
        thread = self._update_thread
        if thread is None:
            return True
        if thread.isRunning():
            self._abort_update_worker()
            thread.quit()
        if not thread.wait(20000):
            return False
        self._release_update_thread(thread)
        return True

    def _release_update_thread(self, thread: QThread) -> None:
        """Drop the QThread after it has fully stopped. Call from the GUI thread."""
        if thread is self._update_thread:
            self._update_thread = None
            self._update_worker = None
            self._download_worker = None
        try:
            thread.finished.disconnect(self._on_update_thread_finished)
        except (RuntimeError, TypeError):
            pass
        if thread in self._finished_update_threads:
            return
        # Keep the Python wrapper until Qt has deleted the C++ object once.
        self._finished_update_threads.append(thread)

        def _drop(*_args, thread: QThread = thread) -> None:
            try:
                self._finished_update_threads.remove(thread)
            except ValueError:
                pass

        thread.destroyed.connect(_drop)
        thread.deleteLater()

    def _abort_source(self) -> None:
        host = self.source_host
        if host is None:
            return
        abort = getattr(host, "abort", None)
        if callable(abort):
            abort()

    def _source_io(self, extra_cancel=None):
        """Worker for one socket call. SQLite stays on this thread, outside it."""

        def run(fn):
            return self._run_source(fn, extra_cancel=extra_cancel)

        return run

    def _run_source(self, fn, *, extra_cancel=None):
        from taskmanager.services.interruptible import run_interruptible

        def cancelled() -> bool:
            if self._shutdown_requested or self._bulk_refresh_cancel:
                return True
            return bool(extra_cancel is not None and extra_cancel())

        self._source_io_depth += 1
        try:
            return run_interruptible(
                fn,
                abort=self._abort_source,
                cancelled=cancelled,
                pump=QApplication.processEvents,
            )
        finally:
            self._source_io_depth -= 1
            if self._source_io_depth == 0 and self._quit_after_io:
                QTimer.singleShot(0, self._quit_from_idle)

    def _quit_from_idle(self) -> None:
        if not self._quit_after_io or self._source_io_depth > 0:
            return
        if not self._wait_update_thread():
            return
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _show_update_checking_ui(self, message: str) -> None:
        if self._update_quiet:
            return
        host = self._update_host()
        host._update_panel.show()
        host._update_label.setText(message)
        host._update_progress.hide()
        host._update_cancel_btn.hide()
        host._update_restart_btn.hide()
        self._status_progress(message)

    def _hide_update_panel(self) -> None:
        for host in {self, self._update_ui} - {None}:
            host._update_panel.hide()
            host._update_progress.show()
            host._update_cancel_btn.show()
            host._update_restart_btn.hide()
            host._update_progress.setRange(0, 100)
            host._update_progress.setValue(0)
        self._pending_update_path = None

    def _on_update_thread_finished(self) -> None:
        sender = self.sender()
        if not isinstance(sender, QThread):
            return
        # finished is emitted inside QThread::finish, before that call returns.
        if not sender.wait(20000):
            return
        self._release_update_thread(sender)

    def _on_search_changed(self, text: str) -> None:
        self._search_query = text.strip()
        self.reload_current_tab()

    def _on_hidden_toggled(self, checked: bool) -> None:
        self._show_hidden = checked
        if checked and self._show_archive:
            self.archive_cb.blockSignals(True)
            self.archive_cb.setChecked(False)
            self.archive_cb.blockSignals(False)
            self._show_archive = False
        self._sync_mode_actions()
        self.reload_current_tab()

    def _on_archive_toggled(self, checked: bool) -> None:
        self._show_archive = checked
        if checked and self._show_hidden:
            self.hidden_cb.blockSignals(True)
            self.hidden_cb.setChecked(False)
            self.hidden_cb.blockSignals(False)
            self._show_hidden = False
        self._sync_mode_actions()
        self.reload_current_tab()

    def _on_tab_changed(self, _index: int) -> None:
        if self._dropdown_mode:
            self._update_selection_counter()
            self._sync_mode_actions()
            return
        self.reload_current_tab()
        self._sync_mode_actions()

    def _on_tab_moved(self, _from: int, _to: int) -> None:
        if self._dropdown_mode:
            return
        ids: list[int] = []
        for i in range(self.tabs.count()):
            pid = self.tabs.tabBar().tabData(i)
            if pid is not None:
                ids.append(int(pid))
        try:
            self.service.reorder_projects(ids)
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            self.reload_projects()

    def _show_tab_context_menu(self, pos) -> None:
        tab_bar = self.tabs.tabBar()
        index = tab_bar.tabAt(pos)
        if index < 0:
            return
        self.tabs.setCurrentIndex(index)
        menu = self._tab_context_menu(index)
        menu.exec(tab_bar.mapToGlobal(pos))

    def _tab_context_menu(self, index: int) -> QMenu:
        menu = QMenu(self)
        if self._dropdown_mode:
            if index == 0:
                menu.addAction("Изменить", self.rename_current_project)
                menu.addAction("Открыть папку", self.open_current_project_folder)
                menu.addAction("Удалить", self.delete_current_project)
                menu.addAction("Закрыть все", lambda: self._close_task_tabs())
            else:
                menu.addAction(
                    "Закрыть вкладку",
                    lambda idx=index: self._on_task_tab_close_requested(idx),
                )
                menu.addAction("Закрыть все", lambda: self._close_task_tabs())
                menu.addAction(
                    "Закрыть все, кроме текущей",
                    lambda: self._close_task_tabs(keep_current=True),
                )
                menu.addAction(
                    "Закрыть все справа",
                    lambda: self._close_task_tabs(right=True),
                )
                menu.addAction(
                    "Закрыть все слева",
                    lambda: self._close_task_tabs(left=True),
                )
        else:
            menu.addAction("Изменить", self.rename_current_project)
            menu.addAction("Открыть папку", self.open_current_project_folder)
            menu.addAction("Удалить", self.delete_current_project)
        return menu

    def _ensure_context_row_selected(self, table: QTableWidget, index) -> None:
        """Select the clicked row only if it is not already in the selection."""
        if not index.isValid():
            return
        model = table.selectionModel()
        selected_rows = (
            {i.row() for i in model.selectedRows()} if model is not None else set()
        )
        if index.row() not in selected_rows:
            table.selectRow(index.row())

    def _show_context_menu(self, table: QTableWidget, pos) -> None:
        index = table.indexAt(pos)
        self._ensure_context_row_selected(table, index)
        if self._show_cell_value_menu(table, index, pos):
            return
        task_ids = self.selected_task_ids()
        task_id = task_ids[0] if len(task_ids) == 1 else None
        menu = QMenu(self)
        if self._dropdown_mode and not self._show_archive and task_ids:
            label = (
                "Открыть вкладку"
                if len(task_ids) == 1
                else f"Открыть вкладки ({len(task_ids)})"
            )
            menu.addAction(label, self._open_selected_in_tabs)
            menu.addSeparator()
        if not self._show_archive:
            menu.addAction("Изменить", self.edit_selected_task)
        menu.addAction("Копировать номер", self.copy_selected_task_number)
        menu.addAction("Открыть папку", self.open_selected_folder)
        if self._show_archive:
            menu.addAction("Вернуть", self.restore_selected_task)
        else:
            menu.addAction("В архив", self.archive_selected_task)
            if self._show_hidden:
                menu.addAction("Показать", self.unhide_selected_tasks)
            else:
                menu.addAction("Скрыть", self.hide_selected_tasks)
            if task_ids:
                priority_menu = menu.addMenu("Приоритет")
                self._build_priority_menu(priority_menu, task_ids)
            menu.addAction("Удалить", self.delete_selected_task)
            if task_id is not None:
                menu.addAction("Событие…", self.add_reminder_for_selected)

        if not self._show_archive and self._selected_source_task_ids():
            menu.addSeparator()
            menu.addAction(
                "Обновить из источника…", self.refresh_selected_from_source
            )
            menu.addAction(
                "Скачать файлы источника…", self.download_selected_source_files
            )

        if task_id is not None:
            try:
                task = self.service.get_task(task_id)
            except ServiceError:
                task = None
            if task and task.links:
                links_menu = menu.addMenu("Открыть ссылку")
                for link in task.links:
                    links_menu.addAction(
                        link.name,
                        lambda checked=False, t=link.target: self._open_link(t),
                    )

        menu.exec(table.viewport().mapToGlobal(pos))

    def _task_on_context_row(self, table: QTableWidget, row: int) -> Task | None:
        item = table.item(row, COL_NUMBER)
        if item is None:
            return None
        value = item.data(TASK_ID_ROLE)
        if value is None:
            return None
        try:
            return self.service.get_task(int(value))
        except ServiceError:
            return None

    def _show_cell_value_menu(self, table: QTableWidget, index, pos) -> bool:
        """Priority or workflow list for the clicked cell. False keeps the row menu."""
        if self._show_archive or not index.isValid():
            return False
        column = index.column()
        if column != COL_PRIORITY and column != COL_STATUS:
            return False
        task = self._task_on_context_row(table, index.row())
        if task is None or task.id is None:
            return False
        if column == COL_PRIORITY:
            self._exec_priority_value_menu(table, pos, task)
            return True
        if task.has_source:
            return False
        self._exec_workflow_value_menu(table, pos, task)
        return True

    def _exec_cell_menu(self, menu: QMenu, table: QTableWidget, pos) -> None:
        previous = self._cell_value_menu
        self._cell_value_menu = menu
        if previous is not None:
            previous.deleteLater()
        menu.exec(table.viewport().mapToGlobal(pos))

    def _exec_priority_value_menu(
        self, table: QTableWidget, pos, task: Task
    ) -> None:
        task_ids = self.selected_task_ids()
        if not task_ids:
            return
        menu = QMenu(self)
        self._build_priority_menu(menu, task_ids)
        self._exec_cell_menu(menu, table, pos)

    def _build_priority_menu(self, menu: QMenu, task_ids: list[int]) -> None:
        """Colored priority rows; a check mark when every selected task matches."""
        priorities = self._priorities_for_ids(task_ids)
        ids = list(priorities)
        for value in range(PRIORITY_MIN, PRIORITY_MAX + 1):
            all_match = bool(ids) and all(
                priorities[tid] == value for tid in ids
            )
            action = QWidgetAction(menu)
            row = _PriorityValueRow(value, checked=all_match)
            action.setDefaultWidget(row)
            row.bind_action(action)
            action.triggered.connect(
                lambda checked=False, v=value, tids=ids, m=menu: (
                    self._commit_priority_menu(m, tids, v)
                )
            )
            menu.addAction(action)

    def _priorities_for_ids(self, task_ids: list[int]) -> dict[int, int]:
        result: dict[int, int] = {}
        for task_id in task_ids:
            try:
                task = self.service.get_task(task_id)
            except ServiceError:
                continue
            result[task_id] = clamp_priority(task.priority)
        return result

    def _exec_workflow_value_menu(
        self, table: QTableWidget, pos, task: Task
    ) -> None:
        task_id = task.id
        if task_id is None:
            return
        current = task.workflow_status
        menu = QMenu(self)
        for status, label in WORKFLOW_STATUS_LABELS.items():
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(status == current)
            action.triggered.connect(
                lambda checked=False, s=status, tid=task_id, cur=current, m=menu: (
                    self._commit_menu_workflow(m, tid, s, cur)
                )
            )
        self._exec_cell_menu(menu, table, pos)

    def _commit_priority_menu(
        self, menu: QMenu, task_ids: list[int], priority: int
    ) -> None:
        menu.close()
        self._write_clicked_priorities(task_ids, priority)

    def _commit_menu_workflow(
        self,
        menu: QMenu,
        task_id: int,
        status: WorkflowStatus,
        current: WorkflowStatus,
    ) -> None:
        menu.close()
        self._write_clicked_workflow(task_id, status, current)

    def _write_clicked_priorities(self, task_ids: list[int], priority: int) -> None:
        chosen = clamp_priority(priority)
        changed = 0
        for task_id in task_ids:
            try:
                task = self.service.get_task(task_id)
            except ServiceError:
                continue
            if clamp_priority(task.priority) == chosen:
                continue
            try:
                self.service.update_task(task_id, UpdateTaskRequest(priority=chosen))
            except ServiceError as exc:
                logger.debug("Priority menu update failed id=%s: %s", task_id, exc)
                QMessageBox.warning(self, "Ошибка", str(exc))
                return
            changed += 1
            logger.debug("UI: priority from menu id=%s value=%s", task_id, chosen)
        if changed:
            self.reload_current_tab()

    def _write_clicked_workflow(
        self,
        task_id: int,
        status: WorkflowStatus,
        current: WorkflowStatus,
    ) -> None:
        if status == current:
            return
        try:
            self.service.update_task(
                task_id, UpdateTaskRequest(workflow_status=status)
            )
        except ServiceError as exc:
            logger.debug("Workflow menu update failed id=%s: %s", task_id, exc)
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        logger.debug(
            "UI: workflow status from menu id=%s value=%s", task_id, status.value
        )
        self.reload_current_tab()

    def _open_link(self, target: str) -> None:
        try:
            open_target(target)
        except PlatformOpenError as exc:
            QMessageBox.warning(self, "Предупреждение", str(exc))

    def bring_to_front(self) -> None:
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event: QCloseEvent) -> None:  # type: ignore[override]
        if self._close_without_quit:
            event.accept()
            return
        if not self._shutdown_requested and self._dropdown_mode and self._has_dirty_task_tab():
            answer = QMessageBox.question(
                self,
                "Несохранённые изменения",
                "Есть несохранённые изменения на вкладках. Выйти без сохранения?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self._shutdown_requested = True
        self._quit_after_io = True
        self._bulk_refresh_cancel = True
        self._abort_source()
        self._abort_update_worker()
        if self._source_io_depth > 0:
            event.ignore()
            return
        if not self._wait_update_thread():
            event.ignore()
            return
        event.accept()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _has_dirty_task_tab(self) -> bool:
        for i in range(1, self.tabs.count()):
            widget = self.tabs.widget(i)
            if isinstance(widget, _TaskDetailTab) and widget.is_dirty():
                return True
        return False

    def open_reminders(self) -> None:
        if self._reminders_window is None:
            self._reminders_window = RemindersWindow(
                self.service, self, settings_store=self.settings_store
            )
            self._reminders_window.open_task_requested.connect(self.reveal_task)
        self._reminders_window.reload()
        self._reminders_window.show()
        self._reminders_window.raise_()
        self._reminders_window.activateWindow()

    def add_reminder_for_selected(self) -> None:
        task_id = self._require_single_task_id()
        if task_id is None:
            return
        try:
            task = self.service.get_task(task_id)
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        dialog = ReminderEditDialog(self.service, self, task=task)
        if dialog.exec() != ReminderEditDialog.DialogCode.Accepted:
            return
        try:
            dialog.save_to_service()
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        self.reload_current_tab()
        if self._reminders_window is not None:
            self._reminders_window.reload()

    def _reload_open_reminders(self) -> None:
        if self._reminders_window is not None:
            self._reminders_window.reload()

    def reveal_task(self, task_id: int) -> None:
        try:
            task = self.service.get_task(task_id)
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        if task.is_archived:
            if not self._show_archive:
                self.archive_cb.setChecked(True)
        elif task.hidden:
            if not self._show_hidden:
                self.hidden_cb.setChecked(True)
        else:
            if self._show_archive:
                self.archive_cb.setChecked(False)
            if self._show_hidden:
                self.hidden_cb.setChecked(False)
        if self._dropdown_mode:
            idx = self.project_combo.findData(task.project_id)
            if idx >= 0:
                self.project_combo.blockSignals(True)
                self.project_combo.setCurrentIndex(idx)
                self.project_combo.blockSignals(False)
            self.reload_current_tab()
            table = self.current_table()
            if table is not None:
                for row in range(table.rowCount()):
                    item = table.item(row, COL_NUMBER)
                    if item is not None and int(item.data(TASK_ID_ROLE) or 0) == task_id:
                        table.selectRow(row)
                        break
            if not task.is_archived:
                self._open_task_tab(task_id)
            return
        for i in range(self.tabs.count()):
            if self.tabs.tabBar().tabData(i) == task.project_id:
                self.tabs.setCurrentIndex(i)
                break
        self.reload_current_tab()
        table = self.current_table()
        if table is None:
            return
        for row in range(table.rowCount()):
            item = table.item(row, COL_NUMBER)
            if item is not None and int(item.data(TASK_ID_ROLE) or 0) == task_id:
                table.selectRow(row)
                break
        if not task.is_archived and not self._notify_over_editor:
            self.edit_selected_task()

    def _setup_reminder_notifications(self) -> None:
        self._reminder_tray = QSystemTrayIcon(self.windowIcon(), self)
        self._reminder_tray.setToolTip("TaskManager")
        menu = QMenu(self)
        menu.addAction("Открыть", self.bring_to_front)
        menu.addAction("Календарь", self.open_reminders)
        menu.addAction("Настройки", self.open_settings)
        menu.addSeparator()
        menu.addAction("Закрыть", self.close)
        self._reminder_tray.setContextMenu(menu)
        self._reminder_tray.activated.connect(self._on_tray_activated)
        self._reminder_tray.messageClicked.connect(self._on_tray_reminder_clicked)
        self._sync_tray_visibility()
        self._reminder_timer = QTimer(self)
        self._reminder_timer.setInterval(15_000)
        self._reminder_timer.timeout.connect(self._poll_due_reminders)
        self._reminder_timer.start()
        self._pending_notify: tuple[int, datetime, int | None] | None = None
        self._snoozed_until: dict[tuple[int, str], datetime] = {}

    def _sync_tray_visibility(self) -> None:
        if self._reminder_tray is None:
            return
        if self.settings.show_in_tray and QSystemTrayIcon.isSystemTrayAvailable():
            self._reminder_tray.show()
        else:
            self._reminder_tray.hide()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.bring_to_front()

    def _poll_due_reminders(self) -> None:
        now = datetime.now()
        for series, occ, task, project in self.service.list_missed_reminders(now=now):
            if occ <= self._session_started_at:
                continue
            if series.id is None:
                continue
            key = (series.id, occ.isoformat(timespec="seconds"))
            snooze_until = self._snoozed_until.get(key)
            if snooze_until is not None:
                if now < snooze_until:
                    continue
                self._snoozed_until.pop(key, None)
                self._notified_occurrences.discard(key)
            if key in self._notified_occurrences:
                continue
            self._notified_occurrences.add(key)
            self._notify_reminder(series, occ, task, project)

    def _notify_reminder(self, series, occ: datetime, task=None, project=None) -> None:
        repeating = " · повторяемое" if series.is_repeating else ""
        plain = event_text_plain(series.text)
        if task is not None and project is not None:
            title = f"{project.name} / №{task.number}"
        else:
            title = plain
        heading = f"{occ.strftime('%d.%m.%Y %H:%M')}{repeating}"
        body_html = event_popup_html(heading, series.text)
        task_id = task.id if task is not None else None
        if series.id is not None:
            self._pending_notify = (series.id, occ, task_id)
        if (
            self.settings.event_os_notification
            and self._reminder_tray is not None
            and self._reminder_tray.isVisible()
        ):
            self._reminder_tray.showMessage(
                title,
                f"{heading}  {plain}",
                QSystemTrayIcon.MessageIcon.Information,
                8000,
            )
        path = event_ping_path(
            getattr(series, "sound_path", None),
            self.settings.event_sound_path,
            enabled=self.settings.event_sound_enabled,
        )
        if path:
            self._event_sound_player.play(path)
        if self._notify_popup is not None and self._notify_popup.isVisible():
            self._notify_queue.append((title, body_html, series, occ, task_id))
        else:
            self._show_notify_popup(title, body_html, series, occ, task_id)
        self.reload_current_tab()
        if self._reminders_window is not None:
            self._reminders_window.reload()

    def _show_notify_popup(
        self, title: str, body_html: str, series, occ: datetime, task_id: int | None
    ) -> None:
        modal = QApplication.activeModalWidget()
        parent = modal if modal is not None else self
        popup = ReminderNotifyDialog(
            title,
            body_html,
            parent,
            snooze_default_minutes=self.settings.event_snooze_minutes,
        )
        if modal is not None:
            popup.setWindowModality(Qt.WindowModality.ApplicationModal)
            self._notify_over_editor = True
        else:
            popup.setWindowModality(Qt.WindowModality.NonModal)
            self._notify_over_editor = False
        popup.finished.connect(self._event_sound_player.stop)
        popup.finished.connect(self._on_notify_popup_finished)
        if series.id is not None:
            popup.accepted.connect(
                lambda sid=series.id, o=occ: self._acknowledge_occurrence(sid, o)
            )
            popup.snooze_requested.connect(
                lambda minutes, sid=series.id, o=occ: self._snooze_event(
                    sid, o, minutes
                )
            )
            if task_id is not None:
                popup.open_task_requested.connect(
                    lambda tid=task_id: self.reveal_task(tid)
                )
            else:
                popup.open_task_btn.hide()
        self._notify_popup = popup
        popup.show()
        popup.raise_()
        popup.activateWindow()

    def _on_notify_popup_finished(self, _result: int = 0) -> None:
        sender = self.sender()
        if sender is self._notify_popup:
            self._notify_popup = None
        self._notify_over_editor = False
        if not self._notify_queue:
            return
        title, body_html, series, occ, task_id = self._notify_queue.pop(0)
        self._show_notify_popup(title, body_html, series, occ, task_id)

    def _snooze_event(
        self, series_id: int, occ: datetime, minutes: int
    ) -> None:
        key = (series_id, occ.isoformat(timespec="seconds"))
        self._snoozed_until[key] = datetime.now() + timedelta(minutes=int(minutes))
        self._notified_occurrences.add(key)

    def _acknowledge_occurrence(self, series_id: int, occ: datetime) -> None:
        key = (series_id, occ.isoformat(timespec="seconds"))
        self._snoozed_until.pop(key, None)
        try:
            self.service.acknowledge_reminder(series_id, occ)
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
        self.reload_current_tab()
        if self._reminders_window is not None:
            self._reminders_window.reload()

    def _acknowledge_and_reveal(
        self, series_id: int, occ: datetime, task_id: int
    ) -> None:
        self._acknowledge_occurrence(series_id, occ)
        self.reveal_task(task_id)

    def _on_tray_reminder_clicked(self) -> None:
        pending = self._pending_notify
        if pending is None:
            return
        series_id, occ, task_id = pending
        if task_id is None:
            self._acknowledge_occurrence(series_id, occ)
            return
        self._acknowledge_and_reveal(series_id, occ, task_id)

    def _check_missing_folders(self) -> None:
        missing = self.service.check_missing_folders()
        if not missing:
            return
        dialog = MissingFoldersDialog(missing, self)
        if dialog.exec() != MissingFoldersDialog.DialogCode.Accepted:
            return
        for task_id in dialog.recreate_ids:
            try:
                self.service.recreate_task_folder(task_id)
            except ServiceError as exc:
                QMessageBox.warning(self, "Ошибка", str(exc))
        for task_id in dialog.clear_ids:
            try:
                self.service.clear_task_folder_flag(task_id)
            except ServiceError as exc:
                QMessageBox.warning(self, "Ошибка", str(exc))
        self.reload_current_tab()


class _SourceItemPreviewDialog(QDialog):
    """Read-only description preview of a Source item with a «Добавить» button."""

    def __init__(self, draft, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Заявка из источника: {draft.number}")
        self.setMinimumSize(560, 400)
        layout = QVBoxLayout(self)
        meta = QLabel(f"№{draft.number}")
        meta.setStyleSheet("font-size: 15px; font-weight: 600;")
        layout.addWidget(meta)
        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)
        browser.setOpenLinks(True)
        browser.setHtml(preview_html(draft.description or ""))
        layout.addWidget(browser, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok is not None:
            ok.setText("Добавить")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class _TaskNumberLabel(QLabel):
    """Header number: a short click copies it; a drag selects text."""

    def __init__(self, number: str, on_copy: Callable[[], None], parent=None) -> None:
        super().__init__(f"№{number}", parent)
        self._number = number
        self._on_copy = on_copy
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self.setStyleSheet("font-size: 16px; font-weight: 600;")
        self.setCursor(Qt.CursorShape.IBeamCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        had_selection = self.hasSelectedText()
        super().mouseReleaseEvent(event)
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if had_selection or self.hasSelectedText():
            return
        QApplication.clipboard().setText(self._number)
        self._on_copy()


def _ask_link_pair(parent: QWidget) -> tuple[str, str] | None:
    dialog = QDialog(parent)
    dialog.setWindowTitle("Ссылка")
    layout = QVBoxLayout(dialog)
    form = QFormLayout()
    name_edit = QLineEdit()
    target_edit = QLineEdit()
    form.addRow("Имя", name_edit)
    form.addRow("URL / путь", target_edit)
    layout.addLayout(form)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    name = name_edit.text().strip()
    target = target_edit.text().strip()
    if not name or not target:
        QMessageBox.warning(parent, "Ошибка", "Укажите имя и URL / путь")
        return None
    return name, target


def _source_file_names(files_dir: Path | None) -> list[str]:
    if files_dir is None:
        return []
    return sorted(
        name
        for name in existing_source_file_names(files_dir)
        if not name.startswith(".") and (files_dir / name).is_file()
    )


class _EmbeddedFieldEditor(QWidget):
    """MarkdownEditor with a «Сохранить» button, embedded in the task tab."""

    def __init__(
        self,
        parent,
        *,
        markdown: str,
        ensure_images_dir: Callable[[], Path] | None,
        images_dir: Path | None,
        image_preview_width: int,
        open_task: Callable[[str], None] | None,
        on_save: Callable[[str], bool],
        on_dirty_changed: Callable[[bool], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_save = on_save
        self._on_dirty_changed = on_dirty_changed
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        self.editor = MarkdownEditor(
            self,
            markdown=markdown,
            ensure_images_dir=ensure_images_dir,
            images_dir=images_dir,
            image_preview_width=image_preview_width,
            open_task=open_task,
        )
        layout.addWidget(self.editor, 1)
        self._last_saved = self.editor.markdown
        self.save_btn = QPushButton("Сохранить")
        self.save_btn.setObjectName("primaryButton")
        self.save_btn.setEnabled(False)
        self.revert_btn = QPushButton("Отменить изменения")
        self.revert_btn.setEnabled(False)
        save_row = QHBoxLayout()
        save_row.addStretch()
        save_row.addWidget(self.revert_btn)
        save_row.addWidget(self.save_btn)
        layout.addLayout(save_row)
        self.editor.text_edit.textChanged.connect(self._update_dirty)
        self.editor.source_edit.textChanged.connect(self._update_dirty)
        self.save_btn.clicked.connect(self._save)
        self.revert_btn.clicked.connect(self._revert)
        save_shortcut = QShortcut(QKeySequence.StandardKey.Save, self)
        save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        save_shortcut.activated.connect(self._save)
        self._update_dirty()

    def is_dirty(self) -> bool:
        return self.editor.markdown != self._last_saved

    def _update_dirty(self, *_args) -> None:
        dirty = self.is_dirty()
        self.save_btn.setEnabled(dirty)
        self.revert_btn.setEnabled(dirty)
        if self._on_dirty_changed is not None:
            self._on_dirty_changed(dirty)

    def save(self) -> bool:
        markdown = self.editor.markdown
        if markdown == self._last_saved:
            return True
        if self._on_save(markdown):
            self._last_saved = markdown
            self._update_dirty()
            return True
        return False

    def _save(self, *_args) -> None:
        self.save()

    def _revert(self, *_args) -> None:
        self.editor.reset_to(self._last_saved)
        self._update_dirty()


class _TaskDetailTab(QWidget):
    """Task detail page shown as a tab in dropdown project mode."""

    def __init__(
        self,
        task: Task,
        service: TaskService,
        settings: Settings,
        save_field: Callable[[int, str, str], bool],
        open_task: Callable[[str], None] | None = None,
        on_dirty_changed: Callable[[bool], None] | None = None,
        open_link: Callable[[str], None] | None = None,
        on_events_changed: Callable[[], None] | None = None,
        on_number_copied: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._task = task
        self._service = service
        self._settings = settings
        self._save_field = save_field
        self._open_task = open_task
        self._on_dirty_changed = on_dirty_changed
        self._open_link = open_link
        self._on_events_changed = on_events_changed
        self._on_number_copied = on_number_copied
        self._read_only = task.is_archived
        self._field_editors: list[_EmbeddedFieldEditor] = []
        self._links_list: QListWidget | None = None
        self._events_list: QListWidget | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)

        header = QHBoxLayout()
        header.addWidget(_TaskNumberLabel(task.number, self._copy_number))
        meta_parts: list[str] = []
        status = task.display_status.strip()
        if status:
            meta_parts.append(status)
        if task.date_end:
            meta_parts.append(f"Срок: {task.date_end.strftime('%d.%m.%Y')}")
        if task.priority != PRIORITY_DEFAULT:
            meta_parts.append(f"Приоритет: {task.priority}")
        if meta_parts:
            meta = QLabel("  ·  ".join(meta_parts))
            meta.setStyleSheet("color: #64748b;")
            header.addWidget(meta)
        header.addStretch()
        outer.addLayout(header)

        images_dir: Path | None = None
        if task.id is not None and task.has_folder:
            try:
                images_dir = self._service.task_folder_path(task.id) / IMAGES_DIR_NAME
            except ServiceError:
                images_dir = None

        tabs = QTabWidget()
        tabs.setDocumentMode(True)
        tabs.addTab(
            self._field_page(
                "description",
                task.description,
                images_dir,
                editable=not self._read_only and not task.has_source,
            ),
            "Описание",
        )
        tabs.addTab(
            self._field_page(
                "comment",
                task.comment,
                images_dir,
                editable=not self._read_only,
            ),
            "Комментарий",
        )
        tabs.addTab(self._history_page(), "История")
        tabs.addTab(self._links_page(), "Ссылки")
        tabs.addTab(self._files_page(), "Файлы")
        tabs.addTab(self._events_page(), "События")
        outer.addWidget(tabs, 1)

    @staticmethod
    def _placeholder(text: str) -> QWidget:
        """Grey hint page used when a tab has no data to show."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        hint = QLabel(text)
        hint.setStyleSheet("color: #64748b;")
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(hint)
        layout.addStretch()
        return page

    def _ensure_images_dir(self, task_id: int) -> Path:
        images = self._service.open_task_folder(task_id) / IMAGES_DIR_NAME
        images.mkdir(parents=True, exist_ok=True)
        return images

    def _copy_number(self) -> None:
        if self._on_number_copied is not None:
            self._on_number_copied()

    def _readonly_markdown_page(self, text: str, images_dir: Path | None) -> QWidget:
        """Same editor as a written field, without typing or saving."""
        return MarkdownEditor(
            self,
            markdown=text or "",
            images_dir=images_dir,
            image_preview_width=self._settings.image_preview_width,
            open_task=self._open_task,
            read_only=True,
        )

    def _field_page(
        self,
        field: str,
        text: str,
        images_dir: Path | None,
        *,
        editable: bool,
    ) -> QWidget:
        if not editable:
            return self._readonly_markdown_page(text, images_dir)
        return self._editable_field_page(field, text, images_dir)

    def _editable_field_page(
        self, field: str, text: str, images_dir: Path | None
    ) -> QWidget:
        task_id = self._task.id
        if task_id is None:
            return self._placeholder("Заявка не сохранена")
        editor = _EmbeddedFieldEditor(
            self,
            markdown=text,
            ensure_images_dir=lambda: self._ensure_images_dir(task_id),
            images_dir=images_dir,
            image_preview_width=self._settings.image_preview_width,
            open_task=self._open_task,
            on_save=lambda md: self._save_field(task_id, field, md),
            on_dirty_changed=lambda _dirty: self._refresh_dirty(),
        )
        self._field_editors.append(editor)
        return editor

    def is_dirty(self) -> bool:
        return any(editor.is_dirty() for editor in self._field_editors)

    def save_all(self) -> bool:
        ok = True
        for editor in self._field_editors:
            if not editor.save():
                ok = False
        return ok

    def _refresh_dirty(self) -> None:
        if self._on_dirty_changed is not None:
            self._on_dirty_changed(self.is_dirty())

    def _history_files_dir(self) -> Path | None:
        task = self._task
        if task.id is None or not task.has_folder:
            return None
        try:
            return source_files_dir(self._service.task_folder_path(task.id))
        except ServiceError:
            return None

    def _history_page(self) -> QWidget:
        task = self._task
        if not task.has_source:
            return self._placeholder(
                "История доступна только у заявок с источником"
            )
        if task.id is None:
            return self._placeholder("История пуста")
        page = history_browser_page(
            self._service.repo.list_history(task.id),
            files_dir=self._history_files_dir(),
            image_preview_width=self._settings.image_preview_width,
        )
        if page is None:
            return self._placeholder("История пуста. Обновите заявку из источника.")
        return page

    def _events_page(self) -> QWidget:
        if self._read_only:
            return self._placeholder("Нет событий")
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        self._events_list = QListWidget()
        self._events_list.itemDoubleClicked.connect(self._edit_event_item)
        layout.addWidget(self._events_list, 1)
        row = QHBoxLayout()
        create_btn = QPushButton("Создать")
        delete_btn = QPushButton("Удалить событие")
        for button in (create_btn, delete_btn):
            button.setObjectName("secondaryButton")
        create_btn.clicked.connect(self._create_event)
        delete_btn.clicked.connect(self._delete_event)
        row.addWidget(create_btn)
        row.addWidget(delete_btn)
        row.addStretch()
        layout.addLayout(row)
        self._reload_events_list()
        return page

    def _reload_events_list(self) -> None:
        widget = self._events_list
        if widget is None:
            return
        widget.clear()
        task_id = self._task.id
        if task_id is None:
            return
        for series in self._service.list_reminders(task_id):
            item = QListWidgetItem(format_reminder_series(series))
            item.setData(Qt.ItemDataRole.UserRole, series.id)
            widget.addItem(item)

    def _create_event(self) -> None:
        if self._task.id is None:
            return
        dialog = ReminderEditDialog(self._service, self, task=self._task)
        if dialog.exec() != ReminderEditDialog.DialogCode.Accepted:
            return
        try:
            dialog.save_to_service()
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        self._reload_events_list()
        if self._on_events_changed is not None:
            self._on_events_changed()

    def _edit_event_item(self, item: QListWidgetItem) -> None:
        rid = item.data(Qt.ItemDataRole.UserRole)
        if rid is None:
            return
        try:
            series = self._service.get_reminder(int(rid))
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        dialog = ReminderEditDialog(
            self._service, self, task=self._task, series=series
        )
        if dialog.exec() != ReminderEditDialog.DialogCode.Accepted:
            return
        try:
            updated = dialog.save_to_service()
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        if updated.task_id != self._task.id:
            self._reload_events_list()
        else:
            item.setText(format_reminder_series(updated))
            item.setData(Qt.ItemDataRole.UserRole, updated.id)
        if self._on_events_changed is not None:
            self._on_events_changed()

    def _delete_event(self) -> None:
        widget = self._events_list
        item = widget.currentItem() if widget is not None else None
        rid = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if rid is None:
            QMessageBox.information(self, "События", "Выберите событие")
            return
        answer = QMessageBox.question(self, "Удаление", "Удалить событие?")
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self._service.delete_reminder(int(rid))
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        self._reload_events_list()
        if self._on_events_changed is not None:
            self._on_events_changed()

    def _links_page(self) -> QWidget:
        if self._read_only and not self._task.links:
            return self._placeholder("Нет ссылок")
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        self._links_list = QListWidget()
        self._links_list.itemDoubleClicked.connect(self._open_link_item)
        layout.addWidget(self._links_list, 1)
        self._fill_links_list()
        if not self._read_only:
            row = QHBoxLayout()
            add_btn = QPushButton("Добавить")
            rename_btn = QPushButton("Переименовать")
            delete_btn = QPushButton("Удалить")
            for button in (add_btn, rename_btn, delete_btn):
                button.setObjectName("secondaryButton")
            add_btn.clicked.connect(self._add_link)
            rename_btn.clicked.connect(self._rename_link)
            delete_btn.clicked.connect(self._delete_link)
            row.addWidget(add_btn)
            row.addWidget(rename_btn)
            row.addWidget(delete_btn)
            row.addStretch()
            layout.addLayout(row)
        return page

    def _fill_links_list(self) -> None:
        widget = self._links_list
        if widget is None:
            return
        widget.clear()
        for link in self._task.links:
            item = QListWidgetItem(f"{link.name} — {link.target}")
            item.setData(Qt.ItemDataRole.UserRole, (link.name, link.target))
            widget.addItem(item)

    def _open_link_item(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if not data or self._open_link is None:
            return
        _name, target = data
        self._open_link(target)

    def _link_pairs(self) -> list[tuple[str, str]]:
        widget = self._links_list
        if widget is None:
            return [(link.name, link.target) for link in self._task.links]
        pairs: list[tuple[str, str]] = []
        for row in range(widget.count()):
            item = widget.item(row)
            data = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if data:
                pairs.append((data[0], data[1]))
        return pairs

    def _persist_links(self, pairs: list[tuple[str, str]]) -> None:
        task_id = self._task.id
        if task_id is None:
            return
        try:
            self._task = self._service.update_task(
                task_id, UpdateTaskRequest(links=pairs)
            )
        except ServiceError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        self._fill_links_list()

    def _add_link(self) -> None:
        pair = _ask_link_pair(self)
        if pair is None:
            return
        self._persist_links([*self._link_pairs(), pair])

    def _rename_link(self) -> None:
        widget = self._links_list
        item = widget.currentItem() if widget is not None else None
        if item is None:
            QMessageBox.information(self, "Ссылки", "Выберите ссылку")
            return
        name, _target = item.data(Qt.ItemDataRole.UserRole)
        new_name, ok = QInputDialog.getText(
            self, "Переименовать", "Имя:", text=name
        )
        if not ok or widget is None:
            return
        new_name = new_name.strip()
        if not new_name:
            QMessageBox.warning(self, "Ошибка", "Введите имя ссылки")
            return
        pairs: list[tuple[str, str]] = []
        for row in range(widget.count()):
            row_item = widget.item(row)
            row_name, row_target = row_item.data(Qt.ItemDataRole.UserRole)
            if row_item is item:
                row_name = new_name
            pairs.append((row_name, row_target))
        self._persist_links(pairs)

    def _delete_link(self) -> None:
        widget = self._links_list
        item = widget.currentItem() if widget is not None else None
        if item is None or widget is None:
            QMessageBox.information(self, "Ссылки", "Выберите ссылку")
            return
        pairs = []
        for row in range(widget.count()):
            row_item = widget.item(row)
            if row_item is item:
                continue
            pairs.append(row_item.data(Qt.ItemDataRole.UserRole))
        self._persist_links(pairs)

    def _files_page(self) -> QWidget:
        task = self._task
        files_dir: Path | None = None
        if task.id is not None and task.has_folder:
            try:
                files_dir = source_files_dir(
                    self._service.task_folder_path(task.id)
                )
            except ServiceError:
                files_dir = None
        names = _source_file_names(files_dir)
        if not names or files_dir is None:
            return self._placeholder("Нет файлов источника")

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        file_list = QListWidget()
        for name in names:
            item = QListWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, str(files_dir / name))
            file_list.addItem(item)
        file_list.itemDoubleClicked.connect(
            lambda item: self._open_source_file(
                Path(item.data(Qt.ItemDataRole.UserRole))
            )
        )
        layout.addWidget(file_list, 1)
        row = QHBoxLayout()
        open_btn = QPushButton("Открыть папку")
        open_btn.setObjectName("secondaryButton")
        open_btn.clicked.connect(lambda: self._open_source_files_dir(files_dir))
        row.addWidget(open_btn)
        row.addStretch()
        layout.addLayout(row)
        return page

    def _open_source_files_dir(self, files_dir: Path) -> None:
        try:
            open_target(str(files_dir))
        except PlatformOpenError as exc:
            QMessageBox.warning(self, "Файлы", str(exc))

    def _open_source_file(self, path: Path) -> None:
        try:
            open_file(path)
        except NoDefaultProgramError:
            program, _selected = QFileDialog.getOpenFileName(
                self,
                "Программа",
                "",
                "Все файлы (*)",
            )
            if not program:
                return
            try:
                open_with_program(program, path)
            except PlatformOpenError as exc:
                QMessageBox.warning(self, "Файлы", str(exc))
        except PlatformOpenError as exc:
            QMessageBox.warning(self, "Файлы", str(exc))
