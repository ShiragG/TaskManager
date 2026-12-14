from pathlib import Path

import pytest

from taskmanager.domain import WorkflowStatus, workflow_status_label
from taskmanager.infrastructure.sqlite_repo import SqliteRepository
from taskmanager.services.settings_service import (
    PROJECT_DISPLAY_TABS,
    Settings,
    SettingsStore,
)
from taskmanager.services.task_service import CreateTaskRequest, TaskService
from taskmanager.ui.main_window import COL_NUMBER, COL_STATUS, MainWindow


pytest.importorskip("PySide6")


def _close_main_window_quietly(window) -> None:
    """Harness close must not ask about dirty tabs or quit the shared QApplication."""
    window._close_without_quit = True


@pytest.fixture
def app_env(tmp_path: Path, qtbot):
    work = tmp_path / "work"
    work.mkdir()
    settings_path = tmp_path / "settings.json"
    store = SettingsStore(settings_path)
    settings = Settings(work_dir=str(work), project_display_mode=PROJECT_DISPLAY_TABS)
    store.save(settings)
    repo = SqliteRepository(tmp_path / "ui.db")
    service = TaskService(repo, settings)
    window = MainWindow(service, settings, store)
    qtbot.addWidget(window, before_close_func=_close_main_window_quietly)
    yield window, service
    repo.close()


def test_reload_projects_fills_only_current_tab(app_env, qtbot, monkeypatch):
    window, service = app_env
    first = service.create_project("First")
    second = service.create_project("Second")
    service.create_task(
        CreateTaskRequest(project_id=first.id, number="1", create_folder=False)
    )
    service.create_task(
        CreateTaskRequest(project_id=second.id, number="2", create_folder=False)
    )
    filled: list[str] = []
    original = window._fill_table

    def spy(table, project):
        filled.append(project.name)
        return original(table, project)

    monkeypatch.setattr(window, "_fill_table", spy)
    window.reload_projects()
    assert window.tabs.count() == 2
    assert filled == [window.tabs.tabText(window.tabs.currentIndex())]
    other = 1 if window.tabs.currentIndex() == 0 else 0
    window.tabs.setCurrentIndex(other)
    assert window.tabs.tabText(other) in filled
    assert filled.count(window.tabs.tabText(other)) >= 1


def test_plain_cell_is_truncated(app_env, qtbot):
    from taskmanager.ui.main_window import COL_DESCRIPTION

    window, service = app_env
    project = service.create_project("Long")
    long_text = "x" * 200
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="1",
            description=long_text,
            create_folder=False,
        )
    )
    window.reload_projects()
    table = window.tabs.widget(0)
    cell = table.item(0, COL_DESCRIPTION).text()
    assert cell.endswith("...")
    assert len(cell) == 123
    assert service.get_task(service.list_tasks(project.id)[0].id).description_plain == long_text


def test_project_table_sort_restored_after_rebuild(app_env, qtbot):
    from PySide6.QtCore import Qt

    from taskmanager.ui.main_window import COL_NUMBER, COL_PRIORITY

    window, service = app_env
    project = service.create_project("Sort")
    service.create_task(
        CreateTaskRequest(
            project_id=project.id, number="2", priority=1, create_folder=False
        )
    )
    service.create_task(
        CreateTaskRequest(
            project_id=project.id, number="1", priority=9, create_folder=False
        )
    )
    window.reload_projects()
    header = window.current_table().horizontalHeader()
    assert header.sortIndicatorSection() == COL_NUMBER
    assert header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder

    header.setSortIndicator(COL_PRIORITY, Qt.SortOrder.DescendingOrder)
    window.reload_projects()
    header = window.current_table().horizontalHeader()
    assert header.sortIndicatorSection() == COL_PRIORITY
    assert header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
    stored = next(item for item in service.list_projects() if item.name == "Sort")
    assert stored.table_sort_column == "priority"
    assert stored.table_sort_direction == "desc"

    window._show_hidden = True
    window.reload_projects()
    header = window.current_table().horizontalHeader()
    assert header.sortIndicatorSection() == COL_PRIORITY
    assert header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder


def test_main_window_creates_project_and_task(app_env, qtbot):
    window, service = app_env
    project = service.create_project("UIDir")
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="1",
            description="ui smoke",
        )
    )
    window.reload_projects()
    assert window.tabs.count() == 1
    assert window.tabs.tabText(0) == "UIDir"
    table = window.tabs.widget(0)
    assert table.rowCount() == 1
    assert table.item(0, 1).text() == "1"
    assert window.tabs.tabBar().isMovable()


def test_tab_reorder_persists(app_env, qtbot):
    window, service = app_env
    service.create_project("First")
    service.create_project("Second")
    window.reload_projects()
    assert [window.tabs.tabText(i) for i in range(window.tabs.count())] == [
        "First",
        "Second",
    ]
    window.tabs.tabBar().moveTab(0, 1)
    names = [p.name for p in service.list_projects()]
    assert names == ["Second", "First"]
    window.reload_projects()
    assert [window.tabs.tabText(i) for i in range(window.tabs.count())] == [
        "Second",
        "First",
    ]


def test_delete_key_removes_selected_tasks(app_env, qtbot, monkeypatch):
    from PySide6.QtGui import QKeySequence, QShortcut
    from PySide6.QtWidgets import QMessageBox

    window, service = app_env
    project = service.create_project("DelDir")
    service.create_task(
        CreateTaskRequest(project_id=project.id, number="1", description="a")
    )
    service.create_task(
        CreateTaskRequest(project_id=project.id, number="2", description="b")
    )
    window.reload_projects()
    table = window.current_table()
    assert table is not None
    assert table.rowCount() == 2
    table.selectRow(0)
    table.setFocus()

    monkeypatch.setattr(
        QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes
    )
    shortcuts = [
        s
        for s in table.findChildren(QShortcut)
        if s.key().matches(QKeySequence.StandardKey.Delete)
        == QKeySequence.SequenceMatch.ExactMatch
    ]
    assert shortcuts, "Delete shortcut should be bound to the task table"
    shortcuts[0].activated.emit()
    assert table.rowCount() == 1
    assert len(service.list_tasks(project.id)) == 1


def test_copy_selected_task_number(app_env, qtbot):
    from PySide6.QtWidgets import QApplication

    window, service = app_env
    project = service.create_project("CopyDir")
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="42-ABC",
            description="copy number",
        )
    )
    window.reload_projects()
    table = window.tabs.widget(0)
    table.selectRow(0)
    window.copy_selected_task_number()
    assert QApplication.clipboard().text() == "42-ABC"
    assert "Номер скопирован" in window.statusBar().currentMessage()


def test_modules_dialog_no_default_razr(tmp_path: Path, qtbot):
    import taskmanager.ui.source_modules_settings as sms
    from PySide6.QtWidgets import QLabel

    from taskmanager.services.source_host import SourceHost
    from taskmanager.ui.source_modules_dialog import SourceModulesSettingsDialog
    from taskmanager.ui.source_modules_settings import HINT_TEXT

    work = tmp_path / "work"
    work.mkdir()
    store = SettingsStore(tmp_path / "settings.json")
    settings = Settings(work_dir=str(work))
    store.save(settings)
    repo = SqliteRepository(tmp_path / "ui-mod.db")
    service = TaskService(repo, settings)
    host = SourceHost(repo, settings, service, modules_base=tmp_path)

    dialog = SourceModulesSettingsDialog(settings, store, host)
    qtbot.addWidget(dialog)
    hint_texts = [
        lb.text() for lb in dialog.findChildren(QLabel) if HINT_TEXT[:40] in lb.text()
    ]
    assert hint_texts, "hint label should be present outside the scroll list"
    assert dialog._modules_widget.collect_configs() == []
    assert not hasattr(sms, "DEFAULT_RAZR_GITHUB")
    repo.close()


def test_import_dialog_empty_catalog_allows_list(tmp_path: Path, qtbot, monkeypatch):
    from taskmanager.services.source_host import ModuleCatalogCache, SourceHost
    from taskmanager.services.source_protocol import SourceListPage
    from taskmanager.services.settings_service import SourceModuleConfig
    from taskmanager.ui.source_import_dialog import SourceImportDialog

    work = tmp_path / "work"
    work.mkdir()
    store = SettingsStore(tmp_path / "settings.json")
    settings = Settings(work_dir=str(work))
    store.save(settings)
    repo = SqliteRepository(tmp_path / "ui-import.db")
    service = TaskService(repo, settings)
    host = SourceHost(repo, settings, service, modules_base=tmp_path)

    class _EmptyMod:
        id = "empty"
        display_name = "Empty"
        version = "1"
        api_version = "1"

        def configure(self, *, login, password, auth_method="password"):
            return None

        def list_statuses(self):
            return []

        def list_priorities(self):
            return []

        def list_items(self, page=1, status_filters=None):
            return SourceListPage(items=[], page=page)

        def get_item(self, external_id):
            raise AssertionError("unused")

        def download_files(self, *a, **k):
            return []

    host._by_id["empty"] = type(
        "L",
        (),
        {
            "config": SourceModuleConfig(
                module_id="empty", display_name="Empty", enabled=True
            ),
            "manifest": None,
            "module": _EmptyMod(),
            "load_error": None,
        },
    )()
    host._catalogs["empty"] = ModuleCatalogCache(statuses=[], priorities=[], error=None)
    monkeypatch.setattr(host, "get_credentials", lambda mid: ("u", "p"))

    dialog = SourceImportDialog(host)
    qtbot.addWidget(dialog)
    assert dialog._catalog_error is None
    assert "нет данных" in dialog.status_btn.text().lower()
    assert dialog.status_btn.isEnabled()
    dialog._load_list()
    assert dialog.hint.text() == "Нет данных"
    repo.close()


def test_import_dialog_scroll_appends_pages(tmp_path: Path, qtbot, monkeypatch):
    from taskmanager.services.source_host import ModuleCatalogCache, SourceHost
    from taskmanager.services.source_protocol import SourceItemSummary, SourceListPage
    from taskmanager.services.settings_service import SourceModuleConfig
    from taskmanager.ui.source_import_dialog import SourceImportDialog

    work = tmp_path / "work"
    work.mkdir()
    store = SettingsStore(tmp_path / "settings.json")
    settings = Settings(work_dir=str(work))
    store.save(settings)
    repo = SqliteRepository(tmp_path / "ui-scroll.db")
    service = TaskService(repo, settings)
    host = SourceHost(repo, settings, service, modules_base=tmp_path)
    calls: list[int] = []

    class _PagedMod:
        id = "paged"
        display_name = "Paged"
        version = "1"
        api_version = "1"

        def configure(self, *, login, password, auth_method="password"):
            return None

        def list_statuses(self):
            return []

        def list_priorities(self):
            return []

        def list_items(self, page=1, status_filters=None):
            calls.append(page)
            if page == 1:
                items = [
                    SourceItemSummary(external_id="1", title="A"),
                    SourceItemSummary(external_id="2", title="B"),
                ]
                return SourceListPage(items=items, page=1, has_more=True)
            if page == 2:
                items = [SourceItemSummary(external_id="3", title="C")]
                return SourceListPage(items=items, page=2, has_more=False)
            return SourceListPage(items=[], page=page, has_more=False)

        def get_item(self, external_id):
            raise AssertionError("unused")

        def download_files(self, *a, **k):
            return []

    host._by_id["paged"] = type(
        "L",
        (),
        {
            "config": SourceModuleConfig(
                module_id="paged", display_name="Paged", enabled=True
            ),
            "manifest": None,
            "module": _PagedMod(),
            "load_error": None,
        },
    )()
    host._catalogs["paged"] = ModuleCatalogCache(statuses=[], priorities=[], error=None)
    monkeypatch.setattr(host, "get_credentials", lambda mid: ("u", "p"))

    dialog = SourceImportDialog(host)
    qtbot.addWidget(dialog)
    dialog._load_list()
    assert calls == [1]
    assert dialog.list_widget.count() == 2
    assert dialog._has_more is True
    assert dialog._page == 1

    # Direct append path (scroll needs a tall viewport to fire valueChanged).
    dialog._fetch_list_page(page=2, append=True)
    assert calls == [1, 2]
    assert dialog.list_widget.count() == 3
    assert dialog._has_more is False

    # No further loads while has_more is false / loading guard.
    dialog._loading = False
    dialog._on_list_scroll(dialog.list_widget.verticalScrollBar().maximum())
    assert calls == [1, 2]

    # Reload replaces from page 1.
    dialog._load_list()
    assert calls == [1, 2, 1]
    assert dialog.list_widget.count() == 2
    repo.close()


def test_import_dialog_checkboxes_and_already_imported(tmp_path: Path, qtbot, monkeypatch):
    from PySide6.QtCore import Qt

    from taskmanager.services.source_host import ModuleCatalogCache, SourceHost
    from taskmanager.services.source_protocol import SourceItemSummary, SourceListPage
    from taskmanager.services.settings_service import SourceModuleConfig
    from taskmanager.ui.source_import_dialog import SourceImportDialog

    work = tmp_path / "work"
    work.mkdir()
    store = SettingsStore(tmp_path / "settings.json")
    settings = Settings(work_dir=str(work))
    store.save(settings)
    repo = SqliteRepository(tmp_path / "ui-import-chk.db")
    service = TaskService(repo, settings)
    project = service.create_project("Imp")
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="imported",
            description="",
            create_folder=False,
            source_module_id="chk",
            external_id="2",
        )
    )
    host = SourceHost(repo, settings, service, modules_base=tmp_path)

    class _Mod:
        id = "chk"
        display_name = "Chk"
        version = "1"
        api_version = "1"

        def configure(self, *, login, password, auth_method="password"):
            return None

        def list_statuses(self):
            return []

        def list_priorities(self):
            return []

        def list_items(self, page=1, status_filters=None):
            return SourceListPage(
                items=[
                    SourceItemSummary(external_id="1", title="New"),
                    SourceItemSummary(external_id="2", title="Done"),
                    SourceItemSummary(external_id="3", title="Also"),
                ],
                page=1,
                has_more=False,
            )

        def get_item(self, external_id):
            raise AssertionError("unused")

        def download_files(self, *a, **k):
            return []

    host._by_id["chk"] = type(
        "L",
        (),
        {
            "config": SourceModuleConfig(
                module_id="chk", display_name="Chk", enabled=True
            ),
            "manifest": None,
            "module": _Mod(),
            "load_error": None,
        },
    )()
    host._catalogs["chk"] = ModuleCatalogCache(statuses=[], priorities=[], error=None)
    monkeypatch.setattr(host, "get_credentials", lambda mid: ("u", "p"))

    dialog = SourceImportDialog(host, project_id=project.id)
    qtbot.addWidget(dialog)
    dialog._load_list()
    assert dialog.list_widget.count() == 3

    item_new = dialog.list_widget.item(0)
    item_done = dialog.list_widget.item(1)
    item_also = dialog.list_widget.item(2)

    assert item_new.flags() & Qt.ItemFlag.ItemIsUserCheckable
    assert item_new.flags() & Qt.ItemFlag.ItemIsEnabled
    assert item_new.checkState() == Qt.CheckState.Unchecked

    assert not (item_done.flags() & Qt.ItemFlag.ItemIsEnabled)
    assert item_done.checkState() == Qt.CheckState.Checked

    dialog._select_all_selectable()
    assert item_new.checkState() == Qt.CheckState.Checked
    assert item_also.checkState() == Qt.CheckState.Checked
    assert item_done.checkState() == Qt.CheckState.Checked
    assert dialog._selectable_checked_ids() == ["1", "3"]
    assert dialog.import_btn.isEnabled()
    repo.close()


def test_module_row_has_auth_check_button(tmp_path: Path, qtbot):
    from PySide6.QtWidgets import QPushButton

    from taskmanager.services.source_host import SourceHost
    from taskmanager.services.settings_service import SourceModuleConfig
    from taskmanager.ui.source_modules_settings import SourceModulesSettingsWidget

    work = tmp_path / "work"
    work.mkdir()
    settings = Settings(work_dir=str(work))
    repo = SqliteRepository(tmp_path / "ui-auth.db")
    service = TaskService(repo, settings)
    host = SourceHost(repo, settings, service, modules_base=tmp_path)
    host._by_id["m"] = type(
        "L",
        (),
        {
            "config": SourceModuleConfig(module_id="m", display_name="M", enabled=True),
            "manifest": None,
            "module": None,
            "load_error": None,
        },
    )()

    widget = SourceModulesSettingsWidget(host)
    qtbot.addWidget(widget)
    labels = [
        b.text()
        for b in widget.findChildren(QPushButton)
        if b.text() == "Проверить вход"
    ]
    assert labels
    repo.close()


def test_context_menu_preserves_multi_selection(app_env, qtbot):
    from PySide6.QtCore import QItemSelectionModel

    from taskmanager.ui.main_window import TASK_ID_ROLE

    window, service = app_env
    project = service.create_project("CtxSel")
    service.create_task(
        CreateTaskRequest(project_id=project.id, number="1", create_folder=False)
    )
    service.create_task(
        CreateTaskRequest(project_id=project.id, number="2", create_folder=False)
    )
    window.reload_projects()
    table = window.current_table()
    assert table is not None
    table.selectRow(0)
    model = table.selectionModel()
    assert model is not None
    model.select(
        table.model().index(1, 0),
        QItemSelectionModel.SelectionFlag.Rows
        | QItemSelectionModel.SelectionFlag.Select,
    )
    assert len(window.selected_task_ids()) == 2

    # Right-click on an already-selected row must not collapse multi-select
    window._ensure_context_row_selected(table, table.model().index(1, COL_NUMBER))
    assert len(window.selected_task_ids()) == 2

    # Clicking a row outside the selection replaces selection with that row
    table.clearSelection()
    table.selectRow(0)
    assert len(window.selected_task_ids()) == 1
    window._ensure_context_row_selected(table, table.model().index(1, COL_NUMBER))
    assert window.selected_task_ids() == [
        int(table.item(1, COL_NUMBER).data(TASK_ID_ROLE))
    ]


def test_context_menu_source_section_for_multi_selection(app_env, qtbot, monkeypatch):
    from PySide6.QtCore import QObject

    from taskmanager.ui import main_window as mw_mod

    class FakeMenu(QObject):
        def __init__(self, *a, **k):
            super().__init__()
            self.labels: list[str] = []

        def addAction(self, *a, **k):
            self.labels.append(a[0] if a else "")
            return None

        def addSeparator(self):
            return None

        def addMenu(self, title):
            sub = FakeMenu()
            sub.labels.append(title)
            return sub

        def exec(self, *_a, **_k):
            return None

    captured: dict[str, FakeMenu] = {}

    def fake_factory(*a, **k):
        menu = FakeMenu()
        captured["menu"] = menu
        return menu

    monkeypatch.setattr(mw_mod, "QMenu", fake_factory)
    window, service = app_env
    project = service.create_project("CtxSrc")
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="1",
            create_folder=False,
            source_module_id="m",
            external_id="x1",
            source_label="M",
        )
    )
    service.create_task(
        CreateTaskRequest(project_id=project.id, number="2", create_folder=False)
    )
    window.reload_projects()
    table = window.current_table()
    from PySide6.QtCore import QItemSelectionModel

    table.selectRow(0)
    model = table.selectionModel()
    model.select(
        table.model().index(1, 0),
        QItemSelectionModel.SelectionFlag.Rows
        | QItemSelectionModel.SelectionFlag.Select,
    )
    assert len(window.selected_task_ids()) == 2
    pos = table.visualItemRect(table.item(1, COL_NUMBER)).center()
    window._show_context_menu(table, pos)
    menu = captured["menu"]
    assert "Обновить из источника…" in menu.labels
    assert "Скачать файлы источника…" in menu.labels


def _open_table_menu(window, table, pos):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QMenu

    found: list[QMenu] = []

    def grab() -> None:
        app = QApplication.instance()
        if app is None:
            return
        for widget in app.topLevelWidgets():
            if isinstance(widget, QMenu) and widget.isVisible():
                found.append(widget)
        for menu in found:
            menu.close()

    QTimer.singleShot(0, grab)
    window._show_context_menu(table, pos)
    assert len(found) == 1
    return found[0]


def _row_for_number(table, number: str) -> int:
    for row in range(table.rowCount()):
        item = table.item(row, COL_NUMBER)
        if item is not None and item.text() == number:
            return row
    raise AssertionError(number)


def _cell_pos(table, row: int, column: int):
    item = table.item(row, column)
    assert item is not None
    return table.visualItemRect(item).center()


def _menu_texts(menu) -> list[str]:
    return [action.text() for action in menu.actions()]


def _priority_menu_rows(menu):
    from PySide6.QtWidgets import QLabel, QWidgetAction

    rows = []
    for action in menu.actions():
        assert isinstance(action, QWidgetAction)
        widget = action.defaultWidget()
        assert widget is not None
        value = widget.findChild(QLabel, "priorityMenuValue")
        mark = widget.findChild(QLabel, "priorityMenuMark")
        assert value is not None and mark is not None
        rows.append((int(value.text()), mark.text(), action, widget))
    return rows


def _rendered_background(widget) -> str:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage

    if widget.width() < 4 or widget.height() < 4:
        widget.resize(96, 28)
    widget.ensurePolished()
    image = QImage(widget.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.white)
    widget.render(image)
    return image.pixelColor(2, 2).name()


def _action_for(rows, value: int):
    for row_value, _mark, action, _widget in rows:
        if row_value == value:
            return action
    raise AssertionError(value)


def _select_rows(table, rows: list[int]) -> None:
    from PySide6.QtCore import QItemSelectionModel

    assert rows
    table.clearSelection()
    table.selectRow(rows[0])
    model = table.selectionModel()
    assert model is not None
    for row in rows[1:]:
        model.select(
            table.model().index(row, 0),
            QItemSelectionModel.SelectionFlag.Rows
            | QItemSelectionModel.SelectionFlag.Select,
        )


def test_priority_context_menu_updates_all_selected(app_env, qtbot):
    from datetime import date

    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication

    from taskmanager.domain import contrast_foreground, priority_color_hex
    from taskmanager.services.task_service import UpdateTaskRequest
    from taskmanager.ui.main_window import COL_DESCRIPTION, COL_PRIORITY

    window, service = app_env
    window.settings.show_priority_colors = False
    project = service.create_project("PriMenu")
    kept = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="1",
            description="описание 1",
            comment="комментарий 1",
            priority=10,
            date_end=date(2026, 5, 1),
            links=[("docs", "https://example.com/1")],
            create_folder=False,
        )
    )
    clicked = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="2",
            description="описание 2",
            comment="комментарий 2",
            priority=7,
            date_end=date(2026, 5, 2),
            links=[("docs", "https://example.com/2")],
            create_folder=False,
        )
    )
    window.reload_projects()
    table = window.current_table()
    assert table is not None
    clicked_row = _row_for_number(table, "2")
    kept_row = _row_for_number(table, "1")
    assert (
        table.item(clicked_row, COL_PRIORITY).background().style()
        == Qt.BrushStyle.NoBrush
    )

    desc_pos = _cell_pos(table, clicked_row, COL_DESCRIPTION)
    assert table.indexAt(desc_pos).column() == COL_DESCRIPTION
    desc_menu = _open_table_menu(window, table, desc_pos)
    assert "Изменить" in _menu_texts(desc_menu)
    assert "Копировать номер" in _menu_texts(desc_menu)

    empty = QPoint(-8, -8)
    assert not table.indexAt(empty).isValid()
    empty_menu = _open_table_menu(window, table, empty)
    assert "Копировать номер" in _menu_texts(empty_menu)
    assert "Изменить" in _menu_texts(empty_menu)

    _select_rows(table, [kept_row, clicked_row])
    assert len(window.selected_task_ids()) == 2
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    previous_style = app.styleSheet()
    app.setStyleSheet(
        "QWidget { background-color: #f1f5f9; color: #0f172a; font-size: 13px; }"
    )
    try:
        menu = _open_table_menu(
            window, table, _cell_pos(table, clicked_row, COL_PRIORITY)
        )
        assert len(window.selected_task_ids()) == 2
        assert "Изменить" not in _menu_texts(menu)
        rows = _priority_menu_rows(menu)
        assert [value for value, _mark, _action, _widget in rows] == list(range(11))
        marks = [mark for _value, mark, _action, _widget in rows]
        assert marks.count("✓") == 0
        for value, _mark, _action, widget in rows:
            background = priority_color_hex(value)
            foreground = contrast_foreground(background)
            assert _rendered_background(widget) == QColor(background).name()
            assert background in widget.styleSheet()
            assert foreground in widget.styleSheet()
            assert (
                widget.palette().color(QPalette.ColorRole.WindowText).name()
                == QColor(foreground).name()
            )
    finally:
        app.setStyleSheet(previous_style)

    calls: list[tuple[int, UpdateTaskRequest]] = []
    selected_during: list[list[int]] = []
    original = service.update_task

    def spy(task_id, request):
        selected_during.append(list(window.selected_task_ids()))
        calls.append((task_id, request))
        return original(task_id, request)

    service.update_task = spy
    try:
        _action_for(rows, 0).trigger()
    finally:
        service.update_task = original

    assert len(selected_during) == 2
    assert set(selected_during[0]) == {kept.id, clicked.id}
    assert set(selected_during[1]) == {kept.id, clicked.id}
    assert calls == [
        (kept.id, UpdateTaskRequest(priority=0)),
        (clicked.id, UpdateTaskRequest(priority=0)),
    ]
    fresh = service.get_task(clicked.id)
    assert fresh.priority == 0
    assert fresh.number == "2"
    assert fresh.description == "описание 2"
    assert fresh.comment == "комментарий 2"
    assert fresh.date_end == date(2026, 5, 2)
    assert [(link.name, link.target) for link in fresh.links] == [
        ("docs", "https://example.com/2")
    ]
    assert fresh.hidden is False
    assert fresh.is_archived is False
    untouched = service.get_task(kept.id)
    assert untouched.priority == 0
    assert untouched.description == "описание 1"
    assert untouched.comment == "комментарий 1"
    assert window.selected_task_ids() == []
    table = window.current_table()
    assert table is not None
    assert table.item(_row_for_number(table, "2"), COL_PRIORITY).text() == "0"
    assert table.item(_row_for_number(table, "1"), COL_PRIORITY).text() == "0"


def test_workflow_context_menu_updates_only_clicked_task(app_env, qtbot):
    from taskmanager.domain import WORKFLOW_STATUS_LABELS
    from taskmanager.services.task_service import UpdateTaskRequest
    from taskmanager.ui.main_window import COL_STATUS

    window, service = app_env
    project = service.create_project("WfMenu")
    kept = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="1",
            description="держим",
            comment="как было",
            workflow_status=WorkflowStatus.IN_PROGRESS,
            create_folder=False,
        )
    )
    clicked = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="2",
            description="меняем",
            comment="тоже",
            workflow_status=WorkflowStatus.NEW,
            create_folder=False,
        )
    )
    window.reload_projects()
    table = window.current_table()
    assert table is not None
    clicked_row = _row_for_number(table, "2")
    kept_row = _row_for_number(table, "1")
    _select_rows(table, [kept_row, clicked_row])
    menu = _open_table_menu(window, table, _cell_pos(table, clicked_row, COL_STATUS))
    assert [action.text() for action in menu.actions()] == list(
        WORKFLOW_STATUS_LABELS.values()
    )
    assert "Изменить" not in _menu_texts(menu)
    checked = [action.text() for action in menu.actions() if action.isChecked()]
    assert checked == [workflow_status_label(WorkflowStatus.NEW)]
    done = next(
        action
        for action in menu.actions()
        if action.text() == workflow_status_label(WorkflowStatus.DONE)
    )
    calls: list[tuple[int, UpdateTaskRequest]] = []
    selected_during: list[list[int]] = []
    original = service.update_task

    def spy(task_id, request):
        selected_during.append(list(window.selected_task_ids()))
        calls.append((task_id, request))
        return original(task_id, request)

    service.update_task = spy
    try:
        done.trigger()
    finally:
        service.update_task = original

    assert len(selected_during) == 1
    assert set(selected_during[0]) == {kept.id, clicked.id}
    assert calls == [
        (clicked.id, UpdateTaskRequest(workflow_status=WorkflowStatus.DONE))
    ]
    fresh = service.get_task(clicked.id)
    assert fresh.workflow_status == WorkflowStatus.DONE
    assert fresh.description == "меняем"
    assert fresh.comment == "тоже"
    assert fresh.number == "2"
    assert fresh.hidden is False
    assert fresh.is_archived is False
    assert service.get_task(kept.id).workflow_status == WorkflowStatus.IN_PROGRESS
    assert service.get_task(kept.id).description == "держим"
    assert window.selected_task_ids() == []
    table = window.current_table()
    assert table is not None
    assert table.item(_row_for_number(table, "2"), COL_STATUS).text() == "Готово"
    assert (
        table.item(_row_for_number(table, "1"), COL_STATUS).text()
        == workflow_status_label(WorkflowStatus.IN_PROGRESS)
    )

    cancelled_row = _row_for_number(table, "2")
    menu = _open_table_menu(
        window, table, _cell_pos(table, cancelled_row, COL_STATUS)
    )
    cancel = next(
        action
        for action in menu.actions()
        if action.text() == workflow_status_label(WorkflowStatus.CANCELLED)
    )
    cancel.trigger()
    cancelled = service.get_task(clicked.id)
    assert cancelled.workflow_status == WorkflowStatus.CANCELLED
    assert cancelled.hidden is False
    assert cancelled.is_archived is False
    table = window.current_table()
    assert table is not None
    assert table.item(_row_for_number(table, "2"), COL_STATUS).text() == "Отменена"
    assert table.item(_row_for_number(table, "1"), COL_STATUS) is not None
    assert window.archive_cb.isChecked() is False
    assert window.hidden_cb.isChecked() is False


def test_sourced_status_context_menu_stays_row_menu(app_env, qtbot):
    from PySide6.QtGui import QColor

    from taskmanager.domain import priority_color_hex
    from taskmanager.ui.main_window import COL_PRIORITY, COL_STATUS

    window, service = app_env
    window.settings.show_priority_colors = False
    project = service.create_project("SrcMenu")
    sourced = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="S1",
            create_folder=False,
            priority=4,
            source_module_id="fake",
            external_id="99",
            source_label="Fake",
            source_status_id="10",
            source_status_label="НАЗНАЧЕНО",
        )
    )
    window.reload_projects()
    table = window.current_table()
    assert table is not None
    row = _row_for_number(table, "S1")
    status_menu = _open_table_menu(window, table, _cell_pos(table, row, COL_STATUS))
    texts = _menu_texts(status_menu)
    assert "Изменить" in texts
    assert "Обновить из источника…" in texts
    assert "Скачать файлы источника…" in texts
    assert "Новая" not in texts
    assert service.get_task(sourced.id).workflow_status == WorkflowStatus.NEW

    priority_menu = _open_table_menu(
        window, table, _cell_pos(table, row, COL_PRIORITY)
    )
    rows = _priority_menu_rows(priority_menu)
    assert [value for value, _mark, _action, _widget in rows] == list(range(11))
    assert [mark for _value, mark, _action, _widget in rows].count("✓") == 1
    checked = next(item for item in rows if item[1] == "✓")
    assert checked[0] == 4
    assert _rendered_background(checked[3]) == QColor(priority_color_hex(4)).name()


def test_archive_value_cells_keep_row_menu(app_env, qtbot):
    from PySide6.QtWidgets import QWidgetAction

    from taskmanager.ui.main_window import COL_PRIORITY, COL_STATUS

    window, service = app_env
    project = service.create_project("ArchMenu")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="9",
            workflow_status=WorkflowStatus.DONE,
            create_folder=False,
        )
    )
    service.archive_task(task.id)
    window.reload_projects()
    window.archive_cb.setChecked(True)
    table = window.current_table()
    assert table is not None
    row = _row_for_number(table, "9")
    for column in (COL_PRIORITY, COL_STATUS):
        menu = _open_table_menu(window, table, _cell_pos(table, row, column))
        texts = _menu_texts(menu)
        assert "Вернуть" in texts
        assert "Копировать номер" in texts
        assert "Изменить" not in texts
        assert "Новая" not in texts
        assert "Готово" not in texts
        assert not any(isinstance(action, QWidgetAction) for action in menu.actions())
    assert service.get_task(task.id).is_archived is True
    assert service.get_task(task.id).priority == 10


def test_context_value_repeat_does_not_call_service(app_env, qtbot):
    from taskmanager.ui.main_window import COL_PRIORITY, COL_STATUS

    window, service = app_env
    project = service.create_project("RepeatMenu")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="4",
            priority=0,
            description="та же",
            workflow_status=WorkflowStatus.WAITING,
            create_folder=False,
        )
    )
    window.reload_projects()
    table = window.current_table()
    assert table is not None
    row = _row_for_number(table, "4")
    table.selectRow(row)
    priority_item = table.item(row, COL_PRIORITY)
    status_item = table.item(row, COL_STATUS)
    calls: list[int] = []
    original = service.update_task

    def spy(task_id, request):
        calls.append(task_id)
        return original(task_id, request)

    service.update_task = spy
    try:
        priority_menu = _open_table_menu(
            window, table, _cell_pos(table, row, COL_PRIORITY)
        )
        current = next(
            action
            for value, _mark, action, _widget in _priority_menu_rows(priority_menu)
            if value == 0
        )
        current.trigger()
        assert calls == []
        assert table.item(row, COL_PRIORITY) is priority_item
        assert service.get_task(task.id).priority == 0
        assert service.get_task(task.id).description == "та же"
        assert window.selected_task_ids() == [task.id]

        status_menu = _open_table_menu(
            window, table, _cell_pos(table, row, COL_STATUS)
        )
        waiting = next(
            action for action in status_menu.actions() if action.text() == "Ждёт"
        )
        assert waiting.isChecked()
        waiting.trigger()
        assert calls == []
        assert table.item(row, COL_STATUS) is status_item
        assert service.get_task(task.id).workflow_status == WorkflowStatus.WAITING
        assert service.get_task(task.id).hidden is False
        assert service.get_task(task.id).is_archived is False
        assert window.selected_task_ids() == [task.id]
    finally:
        service.update_task = original


def test_context_value_menu_error_does_not_reload(app_env, qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from taskmanager.services.task_service import ServiceError, UpdateTaskRequest
    from taskmanager.ui.main_window import COL_PRIORITY, COL_STATUS

    window, service = app_env
    project = service.create_project("ErrMenu")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="5",
            priority=6,
            description="на месте",
            workflow_status=WorkflowStatus.NEW,
            create_folder=False,
        )
    )
    window.reload_projects()
    table = window.current_table()
    assert table is not None
    row = _row_for_number(table, "5")
    table.selectRow(row)
    priority_item = table.item(row, COL_PRIORITY)
    warnings: list[tuple[str, str]] = []
    requests: list[UpdateTaskRequest] = []

    def fail_update(task_id, request):
        requests.append(request)
        raise ServiceError("Сбой записи")

    def capture_warning(*args, **kwargs):
        warnings.append((args[1], args[2]))
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(service, "update_task", fail_update)
    monkeypatch.setattr(QMessageBox, "warning", capture_warning)
    priority_menu = _open_table_menu(
        window, table, _cell_pos(table, row, COL_PRIORITY)
    )
    next(
        action
        for value, _mark, action, _widget in _priority_menu_rows(priority_menu)
        if value == 1
    ).trigger()
    assert requests == [UpdateTaskRequest(priority=1)]
    assert warnings == [("Ошибка", "Сбой записи")]
    assert table.item(row, COL_PRIORITY) is priority_item
    assert table.item(row, COL_PRIORITY).text() == "6"
    assert service.get_task(task.id).priority == 6
    assert service.get_task(task.id).description == "на месте"
    assert window.selected_task_ids() == [task.id]

    status_item = table.item(row, COL_STATUS)
    status_menu = _open_table_menu(window, table, _cell_pos(table, row, COL_STATUS))
    next(
        action for action in status_menu.actions() if action.text() == "В работе"
    ).trigger()
    assert requests[-1] == UpdateTaskRequest(workflow_status=WorkflowStatus.IN_PROGRESS)
    assert warnings[-1] == ("Ошибка", "Сбой записи")
    assert table.item(row, COL_STATUS) is status_item
    assert service.get_task(task.id).workflow_status == WorkflowStatus.NEW
    assert window.selected_task_ids() == [task.id]


def test_hidden_list_priority_and_workflow_menus(app_env, qtbot):
    from taskmanager.services.task_service import UpdateTaskRequest
    from taskmanager.ui.main_window import COL_PRIORITY, COL_STATUS

    window, service = app_env
    project = service.create_project("HidMenu")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="8",
            priority=2,
            workflow_status=WorkflowStatus.IN_PROGRESS,
            create_folder=False,
        )
    )
    service.update_task(task.id, UpdateTaskRequest(hidden=True))
    window.reload_projects()
    window.hidden_cb.setChecked(True)
    table = window.current_table()
    assert table is not None
    row = _row_for_number(table, "8")
    priority_menu = _open_table_menu(
        window, table, _cell_pos(table, row, COL_PRIORITY)
    )
    rows = _priority_menu_rows(priority_menu)
    assert [value for value, _mark, _action, _widget in rows] == list(range(11))
    assert next(mark for value, mark, _action, _widget in rows if value == 2) == "✓"
    next(action for value, _mark, action, _widget in rows if value == 9).trigger()
    assert service.get_task(task.id).priority == 9
    assert service.get_task(task.id).hidden is True
    assert service.get_task(task.id).is_archived is False
    table = window.current_table()
    assert table is not None
    assert table.item(_row_for_number(table, "8"), COL_PRIORITY).text() == "9"

    status_menu = _open_table_menu(
        window,
        table,
        _cell_pos(table, _row_for_number(table, "8"), COL_STATUS),
    )
    assert [action.text() for action in status_menu.actions()] == [
        "Новая",
        "В работе",
        "Ждёт",
        "Готово",
        "Отменена",
    ]
    current = next(
        action for action in status_menu.actions() if action.text() == "В работе"
    )
    assert current.isChecked() is True


def test_delete_disabled_in_archive_mode(app_env, qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    window, service = app_env
    project = service.create_project("ArchDel")
    task = service.create_task(
        CreateTaskRequest(project_id=project.id, number="9", create_folder=False)
    )
    service.archive_task(task.id)
    window.reload_projects()
    window.archive_cb.setChecked(True)
    assert not window.act_delete.isEnabled()
    assert not window.act_delete.isVisible()

    table = window.current_table()
    assert table is not None
    table.selectRow(0)
    prompts: list[str] = []

    def capture_info(*a, **k):
        prompts.append(a[2] if len(a) > 2 else "")
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(QMessageBox, "information", capture_info)
    window.delete_selected_task()
    assert prompts
    assert "архив" in prompts[0].lower()
    assert service.get_task(task.id).is_archived


def test_multi_color_applies_to_all_selected(app_env, qtbot):
    window, service = app_env
    project = service.create_project("Colors")
    t1 = service.create_task(
        CreateTaskRequest(project_id=project.id, number="1", create_folder=False)
    )
    t2 = service.create_task(
        CreateTaskRequest(project_id=project.id, number="2", create_folder=False)
    )
    window.reload_projects()
    table = window.current_table()
    assert table is not None
    from PySide6.QtCore import QItemSelectionModel

    table.selectRow(0)
    model = table.selectionModel()
    assert model is not None
    model.select(
        table.model().index(1, 0),
        QItemSelectionModel.SelectionFlag.Rows
        | QItemSelectionModel.SelectionFlag.Select,
    )
    window._apply_color_to_selection("#ff0000")
    assert service.get_task(t1.id).color == "#ff0000"
    assert service.get_task(t2.id).color == "#ff0000"


def test_status_column_workflow_vs_source(app_env, qtbot):
    window, service = app_env
    project = service.create_project("StatusCol")
    local = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="L1",
            create_folder=False,
            workflow_status=WorkflowStatus.IN_PROGRESS,
        )
    )
    sourced = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="S1",
            create_folder=False,
            source_module_id="fake",
            external_id="99",
            source_label="Fake",
            source_status_id="10",
            source_status_label="НАЗНАЧЕНО",
            workflow_status=WorkflowStatus.NEW,
        )
    )
    window.reload_projects()
    table = window.current_table()
    assert table is not None
    by_number = {
        table.item(r, COL_NUMBER).text(): table.item(r, COL_STATUS).text()
        for r in range(table.rowCount())
    }
    assert by_number["L1"] == workflow_status_label(WorkflowStatus.IN_PROGRESS)
    assert by_number["S1"] == "НАЗНАЧЕНО"
    assert local.display_status == "В работе"
    assert sourced.display_status == "НАЗНАЧЕНО"


def test_number_column_sorts_naturally(app_env, qtbot):
    from PySide6.QtCore import Qt

    window, service = app_env
    project = service.create_project("NatSort")
    for number in ("10а", "2", "10", "2а", "INC-10", "INC-9"):
        service.create_task(
            CreateTaskRequest(
                project_id=project.id, number=number, create_folder=False
            )
        )
    window.reload_projects()
    table = window.current_table()
    assert table is not None
    table.sortItems(COL_NUMBER, Qt.SortOrder.AscendingOrder)
    numbers = [table.item(r, COL_NUMBER).text() for r in range(table.rowCount())]
    assert numbers == ["2", "2а", "10", "10а", "INC-9", "INC-10"]


def test_settings_dialog_tabs_and_event_defaults(app_env, qtbot):
    from PySide6.QtWidgets import QTabWidget

    from taskmanager.ui.settings_dialog import SettingsDialog

    window, _service = app_env
    dialog = SettingsDialog(window.settings, window.settings_store, window)
    qtbot.addWidget(dialog)
    tabs = dialog.findChildren(QTabWidget)
    assert tabs
    tab = tabs[0]
    titles = [tab.tabText(i) for i in range(tab.count())]
    assert titles == ["Общие", "Заявки", "События", "Горячие клавиши"]
    assert dialog.event_sound_cb.isChecked()
    assert dialog.event_os_notification_cb.isChecked()
    assert dialog.snooze_combo.currentData() == 15
    assert dialog._update_panel.isHidden()
    assert dialog.check_updates_on_startup_cb.isChecked()
    assert dialog.image_preview_combo.currentData() == 480
    assert dialog.show_in_tray_cb.isChecked()
    labels = [
        dialog.image_preview_combo.itemText(i)
        for i in range(dialog.image_preview_combo.count())
    ]
    assert labels == ["Уменьшенная", "Средняя", "Исходная"]
    hint = dialog.image_click_hint.text()
    assert "Ctrl+ЛКМ" in hint
    assert "исходн" in hint.lower()


def test_quiet_update_check_skips_uptodate_modal(app_env, qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from taskmanager.services.update_service import LatestRelease
    from taskmanager.version import get_version

    window, _service = app_env
    boxes: list[str] = []

    def capture_info(*_a, **_k):
        boxes.append("info")
        return QMessageBox.StandardButton.Ok

    def capture_warn(*_a, **_k):
        boxes.append("warn")
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(QMessageBox, "information", capture_info)
    monkeypatch.setattr(QMessageBox, "warning", capture_warn)
    current = get_version()
    tag = current if current.lower().startswith("v") else f"v{current}"
    release = LatestRelease(tag=tag, version=current, assets=[])
    monkeypatch.setattr(
        "taskmanager.ui.update_worker.UpdateService.fetch_latest_release",
        lambda self: release,
    )
    window.start_update_check(quiet=True)
    assert window._update_panel.isHidden()
    assert "Проверка обновлений" not in window.statusBar().currentMessage()
    qtbot.waitUntil(lambda: not window._update_busy, timeout=5000)
    assert boxes == []
    assert window._update_panel.isHidden()
    assert "Проверка обновлений" not in window.statusBar().currentMessage()
    assert window.statusBar().currentMessage() == ""


def test_quiet_module_update_check_hides_ui_when_nothing_to_download(
    app_env, qtbot, monkeypatch
):
    from taskmanager.services.module_install import ModuleLatestRelease
    from taskmanager.services.settings_service import SourceModuleConfig

    window, _service = app_env

    class _Host:
        def enabled_modules_with_github(self):
            return [
                SourceModuleConfig(
                    module_id="fake",
                    enabled=True,
                    github_repo="owner/fake",
                    installed_version="1.0.0",
                    display_name="Fake",
                )
            ]

    window.source_host = _Host()
    monkeypatch.setattr(
        "taskmanager.ui.update_worker.fetch_latest_module_release",
        lambda _repo: ModuleLatestRelease(tag="v1.0.0", version="1.0.0", assets=[]),
    )
    window.start_module_update_check(quiet=True)
    assert window._update_panel.isHidden()
    assert "Проверка обновлений модулей" not in window.statusBar().currentMessage()
    qtbot.waitUntil(lambda: not window._update_busy, timeout=5000)
    assert window._update_panel.isHidden()
    assert "Проверка обновлений модулей" not in window.statusBar().currentMessage()
    assert window.statusBar().currentMessage() == ""


def test_module_updates_skipped_when_app_update_in_flight(app_env, qtbot):
    from pathlib import Path

    window, _service = app_env
    window._update_busy = True
    assert window.should_skip_module_updates()
    window.start_module_update_check(quiet=True)

    window._update_busy = False
    window._pending_update_path = Path("/tmp/TaskManager.new")
    assert window.should_skip_module_updates()
    window.start_module_update_check(quiet=True)

    window._pending_update_path = None
    window._skip_module_updates_this_session = True
    assert window.should_skip_module_updates()
    window.start_module_update_check(quiet=True)


def test_settings_close_copies_install_banner(app_env, qtbot):
    from pathlib import Path

    from taskmanager.ui.settings_dialog import SettingsDialog

    window, _service = app_env
    window.show()
    window._pending_update_path = Path("/tmp/TaskManager.new")
    dialog = SettingsDialog(window.settings, window.settings_store, window)
    qtbot.addWidget(dialog)
    dialog.show()
    window._update_ui = dialog
    dialog._update_panel.show()
    dialog._update_label.setText("Обновление готово. «Установить и закрыть»")
    dialog._update_progress.hide()
    dialog._update_cancel_btn.hide()
    dialog._update_restart_btn.show()
    window._on_settings_finished(0)
    assert not window._update_panel.isHidden()
    assert not window._update_restart_btn.isHidden()
    assert "Установить и закрыть" in window._update_label.text()


def test_settings_dialog_keep_priority_on_source_refresh_saves(app_env, qtbot):
    from taskmanager.ui.settings_dialog import SettingsDialog

    window, _service = app_env
    dialog = SettingsDialog(window.settings, window.settings_store, window)
    qtbot.addWidget(dialog)
    assert dialog.keep_priority_on_source_refresh_cb.text() == (
        "Не изменять приоритет при обновлении из источника"
    )
    assert not dialog.keep_priority_on_source_refresh_cb.isChecked()
    dialog.keep_priority_on_source_refresh_cb.setChecked(True)
    dialog._save()
    loaded = window.settings_store.load()
    assert loaded.keep_priority_on_source_refresh is True
    assert window.settings.keep_priority_on_source_refresh is True


def test_settings_dialog_saves_image_size_and_tray(app_env, qtbot):
    from taskmanager.ui.settings_dialog import SettingsDialog

    window, _service = app_env
    dialog = SettingsDialog(window.settings, window.settings_store, window)
    qtbot.addWidget(dialog)
    small_idx = dialog.image_preview_combo.findData(240)
    assert small_idx >= 0
    dialog.image_preview_combo.setCurrentIndex(small_idx)
    dialog.show_in_tray_cb.setChecked(False)
    dialog._save()
    loaded = window.settings_store.load()
    assert loaded.image_preview_width == 240
    assert loaded.show_in_tray is False


def test_tray_menu_actions_and_trigger_shows_window(app_env, qtbot):
    from PySide6.QtWidgets import QSystemTrayIcon

    window, _service = app_env
    tray = window._reminder_tray
    assert tray is not None
    menu = tray.contextMenu()
    assert menu is not None
    labels = [action.text() for action in menu.actions() if not action.isSeparator()]
    assert labels == ["Открыть", "Календарь", "Настройки", "Закрыть"]
    window.showMinimized()
    tray.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)
    assert window.isVisible()
    assert not window.isMinimized()


def test_close_event_quits_even_with_tray(app_env, qtbot, monkeypatch):
    from PySide6.QtWidgets import QApplication

    window, _service = app_env
    window.settings.show_in_tray = True
    window.show()
    quits: list[bool] = []
    monkeypatch.setattr(QApplication, "quit", lambda *_a, **_k: quits.append(True))
    window.close()
    assert not window.isVisible()
    assert quits == [True]


def test_harness_close_skips_prompt_and_quit(app_env, qtbot, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox

    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN
    from taskmanager.ui.main_window import _EmbeddedFieldEditor

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="1",
            description="текст",
            create_folder=False,
        )
    )
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    window._open_task_tab(task.id)
    editor = window.tabs.widget(1).findChild(_EmbeddedFieldEditor)
    assert editor is not None
    editor.editor.set_markdown_mode(True)
    editor.editor.source_edit.setPlainText("правка")
    assert window.tabs.widget(1).is_dirty()
    asked: list[str] = []
    quits: list[bool] = []
    monkeypatch.setattr(
        QMessageBox, "question", lambda *args, **kwargs: asked.append(args[2])
    )
    monkeypatch.setattr(QApplication, "quit", lambda *_a, **_k: quits.append(True))
    window._close_without_quit = True
    window.close()
    assert asked == []
    assert quits == []


def test_status_mark_icon_is_a_circle(qtbot):
    from taskmanager.ui.main_window import status_mark_icon

    icon = status_mark_icon("#ff00ff")
    assert not icon.isNull()
    image = icon.pixmap(16, 16).toImage()
    corner = image.pixelColor(0, 0)
    center = image.pixelColor(image.width() // 2, image.height() // 2)
    assert corner.alpha() == 0
    assert center.alpha() > 200
    assert center.name() == "#ff00ff"
    assert status_mark_icon("nope").isNull()


def test_status_results_fade_progress_holds(app_env, qtbot, monkeypatch):
    from PySide6.QtWidgets import QLabel

    monkeypatch.setattr("taskmanager.ui.main_window.STATUS_RESULT_MS", 80)
    window, _service = app_env
    label = window.statusBar().findChild(QLabel, "selectionCount")
    assert window.statusBar().currentMessage() == ""
    assert label.text() == "Заявок: 0"

    window._status_result("Номер скопирован")
    window._status_progress("Импорт: 1 из 2")
    qtbot.wait(200)
    assert window.statusBar().currentMessage() == "Импорт: 1 из 2"
    assert label.text() == "Заявок: 0"

    window._status_result("Импорт завершён: создано 2")
    assert window.statusBar().currentMessage() == "Импорт завершён: создано 2"
    qtbot.waitUntil(lambda: window.statusBar().currentMessage() == "", timeout=2000)
    assert label.text() == "Заявок: 0"


def test_selection_counter_follows_current_list(app_env, qtbot):
    from PySide6.QtCore import QItemSelectionModel
    from PySide6.QtWidgets import QLabel

    from taskmanager.services.task_service import UpdateTaskRequest

    window, service = app_env
    project = service.create_project("Count")
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="1",
            description="needle",
            create_folder=False,
        )
    )
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="2",
            description="other",
            create_folder=False,
        )
    )
    archived = service.create_task(
        CreateTaskRequest(
            project_id=project.id, number="3", description="old", create_folder=False
        )
    )
    service.archive_task(archived.id)
    hidden = service.create_task(
        CreateTaskRequest(
            project_id=project.id, number="4", description="hide", create_folder=False
        )
    )
    service.update_task(hidden.id, UpdateTaskRequest(hidden=True))
    other = service.create_project("Other")
    service.create_task(
        CreateTaskRequest(
            project_id=other.id, number="9", description="elsewhere", create_folder=False
        )
    )
    window.reload_projects()
    label = window.statusBar().findChild(QLabel, "selectionCount")
    assert label is window._selection_count
    assert window.statusBar().currentMessage() == ""
    assert label.text() == "Заявок: 2"

    window.statusBar().showMessage("Номер скопирован")
    table = window.current_table()
    assert table is not None
    table.selectRow(0)
    assert window.statusBar().currentMessage() == "Номер скопирован"
    assert label.text() == "Выделено 1 из 2"
    model = table.selectionModel()
    assert model is not None
    model.select(
        table.model().index(1, 0),
        QItemSelectionModel.SelectionFlag.Rows
        | QItemSelectionModel.SelectionFlag.Select,
    )
    assert label.text() == "Выделено 2 из 2"
    table.clearSelection()
    assert label.text() == "Заявок: 2"
    assert window.statusBar().currentMessage() == "Номер скопирован"

    window.search_edit.setText("needle")
    assert label.text() == "Заявок: 1"
    window.search_edit.setText("")
    assert label.text() == "Заявок: 2"

    window.archive_cb.setChecked(True)
    assert label.text() == "Заявок: 1"
    window.archive_cb.setChecked(False)
    window.hidden_cb.setChecked(True)
    assert label.text() == "Заявок: 1"
    window.hidden_cb.setChecked(False)
    assert label.text() == "Заявок: 2"

    window.tabs.setCurrentIndex(1)
    assert window.tabs.tabText(1) == "Other"
    assert label.text() == "Заявок: 1"
    window.tabs.setCurrentIndex(0)
    assert label.text() == "Заявок: 2"
    assert window.statusBar().currentMessage() == "Номер скопирован"


def test_row_paints_task_color_priority_status_mark_and_deadline(app_env, qtbot):
    from datetime import date, timedelta

    from taskmanager.domain import contrast_foreground, priority_color_hex
    from taskmanager.services.settings_service import SourceStatusHighlight
    from taskmanager.ui.main_window import COL_DATE, COL_DESCRIPTION, COL_PRIORITY, COL_STATUS

    window, service = app_env
    window.settings.warning_color = "#0000ff"
    window.settings.highlight_warnings = True
    window.settings.warning_lead_days = 1
    window.settings.show_priority_colors = True
    window.settings.source_status_highlights = {
        "fake": SourceStatusHighlight(
            enabled=True,
            colors={"10": "#ff00ff", "99": "#123456"},
            labels={"10": "НАЗНАЧЕНО", "99": "Архивный"},
        )
    }
    project = service.create_project("Paint")
    today = date.today()
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="L1",
            priority=10,
            date_end=today,
            create_folder=False,
            workflow_status=WorkflowStatus.IN_PROGRESS,
        )
    )
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="S1",
            priority=0,
            color="#ffff00",
            date_end=today,
            create_folder=False,
            source_module_id="fake",
            external_id="1",
            source_label="Fake",
            source_status_id="10",
            source_status_label="НАЗНАЧЕНО",
        )
    )
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="S2",
            priority=10,
            color="#00ff00",
            date_end=today + timedelta(days=30),
            create_folder=False,
            source_module_id="fake",
            external_id="2",
            source_label="Fake",
            source_status_id="11",
            source_status_label="Без цвета",
        )
    )
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="S4",
            create_folder=False,
            source_module_id="fake",
            external_id="4",
            source_label="Fake",
            source_status_id="99",
            source_status_label="Архивный",
        )
    )
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="S5",
            create_folder=False,
            source_module_id="other",
            external_id="5",
            source_label="Other",
            source_status_id="10",
            source_status_label="НАЗНАЧЕНО",
        )
    )
    window.reload_projects()
    table = window.current_table()
    assert table is not None

    def cell(number: str, column: int):
        for row in range(table.rowCount()):
            if table.item(row, COL_NUMBER).text() == number:
                return table.item(row, column)
        raise AssertionError(number)

    local_priority = cell("L1", COL_PRIORITY)
    local_status = cell("L1", COL_STATUS)
    local_date = cell("L1", COL_DATE)
    assert local_status.icon().isNull()
    assert local_date.foreground().color().name() == "#0000ff"
    assert local_priority.foreground().color().name() == contrast_foreground(
        priority_color_hex(10)
    )
    assert local_priority.foreground().color().name() != "#0000ff"

    marked = cell("S1", COL_STATUS)
    marked_date = cell("S1", COL_DATE)
    marked_priority = cell("S1", COL_PRIORITY)
    marked_description = cell("S1", COL_DESCRIPTION)
    assert not marked.icon().isNull()
    assert marked.background().color().name() == "#ffff00"
    assert marked.background().color().name() != "#ff00ff"
    assert marked_date.background().color().name() == "#ffff00"
    assert marked_date.foreground().color().name() == "#0000ff"
    assert marked_description.foreground().color().name() == contrast_foreground("#ffff00")
    assert marked_description.foreground().color().name() != "#0000ff"
    assert marked_priority.background().color().name() == priority_color_hex(0)
    assert marked_priority.foreground().color().name() == contrast_foreground(
        priority_color_hex(0)
    )
    assert marked_priority.foreground().color().name() != "#0000ff"

    plain_status = cell("S2", COL_STATUS)
    plain_date = cell("S2", COL_DATE)
    assert plain_status.icon().isNull()
    assert plain_date.foreground().color().name() == contrast_foreground("#00ff00")
    assert plain_date.foreground().color().name() != "#0000ff"
    assert not cell("S4", COL_STATUS).icon().isNull()
    assert cell("S5", COL_STATUS).icon().isNull()

    window.settings.source_status_highlights["fake"].enabled = False
    window.reload_current_tab()
    table = window.current_table()
    assert table is not None

    def cell_after(number: str, column: int):
        for row in range(table.rowCount()):
            if table.item(row, COL_NUMBER).text() == number:
                return table.item(row, column)
        raise AssertionError(number)

    assert cell_after("S1", COL_STATUS).icon().isNull()
    assert cell_after("S4", COL_STATUS).icon().isNull()
    assert cell_after("S1", COL_DATE).foreground().color().name() == "#0000ff"


def test_workflow_status_mark_only_on_tasks_without_source(app_env, qtbot):
    window, service = app_env
    window.settings.highlight_workflow_statuses = True
    window.settings.workflow_status_colors = {
        "in_progress": "#112233",
        "new": "#abcdef",
    }
    project = service.create_project("WorkColors")
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="L1",
            create_folder=False,
            workflow_status=WorkflowStatus.IN_PROGRESS,
        )
    )
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="L2",
            create_folder=False,
            workflow_status=WorkflowStatus.DONE,
        )
    )
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="S1",
            create_folder=False,
            workflow_status=WorkflowStatus.IN_PROGRESS,
            source_module_id="fake",
            external_id="1",
            source_label="Fake",
            source_status_id="10",
            source_status_label="НАЗНАЧЕНО",
        )
    )
    window.reload_projects()
    table = window.current_table()
    assert table is not None

    def cell(number: str):
        for row in range(table.rowCount()):
            if table.item(row, COL_NUMBER).text() == number:
                return table.item(row, COL_STATUS)
        raise AssertionError(number)

    def center(icon) -> str:
        image = icon.pixmap(16, 16).toImage()
        return image.pixelColor(image.width() // 2, image.height() // 2).name()

    marked = cell("L1")
    assert not marked.icon().isNull()
    assert center(marked.icon()) == "#112233"
    assert cell("L2").icon().isNull()
    assert cell("S1").icon().isNull()

    window.settings.highlight_workflow_statuses = False
    window.reload_current_tab()
    table = window.current_table()
    assert table is not None

    def cell_after(number: str):
        for row in range(table.rowCount()):
            if table.item(row, COL_NUMBER).text() == number:
                return table.item(row, COL_STATUS)
        raise AssertionError(number)

    assert cell_after("L1").icon().isNull()
    assert window.settings.workflow_status_colors["in_progress"] == "#112233"


def test_status_color_dialog_rows_reset_and_notice(qtbot):
    from taskmanager.ui.source_modules_dialog import (
        CATALOG_UNAVAILABLE,
        SourceStatusColorsDialog,
        status_color_rows,
    )

    rows = status_color_rows(
        [("10", "НАЗНАЧЕНО"), ("10", "дубль"), ("3", "  ")],
        {"10": "#FF0000", "99": "#00ff00"},
        {"10": "старое", "99": "Ушедший", "3": "запас"},
    )
    assert rows == [
        ("10", "НАЗНАЧЕНО", "#FF0000"),
        ("3", "запас", ""),
        ("99", "Ушедший", "#00ff00"),
    ]
    assert status_color_rows(
        [],
        {"99": "#00ff00"},
        {"99": "Ушедший", "3": "Без цвета"},
    ) == [
        ("99", "Ушедший", "#00ff00"),
        ("3", "Без цвета", ""),
    ]

    dialog = SourceStatusColorsDialog(rows, catalog_unavailable=True)
    qtbot.addWidget(dialog)
    assert not dialog.notice.isHidden()
    assert dialog.notice.text() == CATALOG_UNAVAILABLE
    editor = dialog._editors[0]
    assert editor.color == "#ff0000"
    editor.reset_btn.click()
    assert editor.color == ""
    colors, labels = dialog.collect()
    assert "10" not in colors
    assert labels["10"] == "НАЗНАЧЕНО"
    assert colors["99"] == "#00ff00"
    assert labels["3"] == "запас"

    fresh = SourceStatusColorsDialog(
        [("1", "A", "")], catalog_unavailable=False
    )
    qtbot.addWidget(fresh)
    assert fresh.notice.isHidden()


def test_status_color_pick_sets_swatch(qtbot, monkeypatch):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog

    from taskmanager.ui.source_modules_dialog import SourceStatusColorsDialog

    dialog = SourceStatusColorsDialog(
        [("10", "НАЗНАЧЕНО", "")], catalog_unavailable=False
    )
    qtbot.addWidget(dialog)
    monkeypatch.setattr(QColorDialog, "getColor", lambda *_a, **_k: QColor("#112233"))
    dialog._editors[0].swatch.click()
    assert dialog._editors[0].color == "#112233"
    colors, labels = dialog.collect()
    assert colors == {"10": "#112233"}
    assert labels == {"10": "НАЗНАЧЕНО"}


def test_module_card_status_highlights_survive_uninstall(tmp_path, qtbot, monkeypatch):
    from PySide6.QtWidgets import QCheckBox, QPushButton

    from taskmanager.services.settings_service import (
        SourceModuleConfig,
        SourceStatusHighlight,
        source_status_mark_color,
    )
    from taskmanager.services.source_host import SourceHost
    from taskmanager.services.source_protocol import SourceStatusOption
    from taskmanager.ui.source_modules_dialog import (
        SourceModulesSettingsDialog,
        SourceStatusColorsDialog,
    )
    from taskmanager.ui.source_modules_settings import SourceModulesSettingsWidget

    work = tmp_path / "work"
    work.mkdir()
    store = SettingsStore(tmp_path / "settings.json")
    settings = Settings(
        work_dir=str(work),
        source_status_highlights={
            "m": SourceStatusHighlight(
                enabled=True,
                colors={"1": "#aabbcc"},
                labels={"1": "Старое"},
            ),
            "gone": SourceStatusHighlight(
                enabled=True,
                colors={"9": "#010203"},
                labels={"9": "Чужой"},
            ),
        },
    )
    store.save(settings)
    repo = SqliteRepository(tmp_path / "ui-status-color.db")
    service = TaskService(repo, settings)
    host = SourceHost(repo, settings, service, modules_base=tmp_path)
    host._by_id["m"] = type(
        "L",
        (),
        {
            "config": SourceModuleConfig(
                module_id="m", display_name="M", enabled=False
            ),
            "manifest": None,
            "module": None,
            "load_error": None,
        },
    )()

    widget = SourceModulesSettingsWidget(host, settings=settings)
    qtbot.addWidget(widget)
    row = widget._rows[0]
    assert row.highlight_cb.text() == "Подсвечивать статусы"
    assert row.highlight_cb.isChecked()
    assert not row.enabled_cb.isChecked()
    assert row.status_colors_btn.isEnabled()
    assert any(
        box.text() == "Подсвечивать статусы" for box in widget.findChildren(QCheckBox)
    )
    assert any(
        button.text() == "Цвета статусов…" for button in widget.findChildren(QPushButton)
    )

    widget._add_blank()
    blank = widget._rows[-1]
    assert not blank.status_colors_btn.isEnabled()
    assert not blank.highlight_cb.isEnabled()

    monkeypatch.setattr(host, "status_catalog", lambda _mid: ([], "down"))

    def reject_exec(self):
        assert not self.notice.isHidden()
        assert [editor.status_id for editor in self._editors] == ["1"]
        assert self._editors[0].label_text == "Старое"
        return SourceStatusColorsDialog.DialogCode.Rejected

    monkeypatch.setattr(SourceStatusColorsDialog, "exec", reject_exec)
    row._open_status_colors()
    assert row._status_colors == {"1": "#aabbcc"}

    monkeypatch.setattr(
        host,
        "status_catalog",
        lambda _mid: ([SourceStatusOption("10", "НАЗНАЧЕНО", False)], None),
    )

    def accept_exec(self):
        ids = [editor.status_id for editor in self._editors]
        assert ids == ["10", "1"]
        assert self._editors[0].label_text == "НАЗНАЧЕНО"
        assert self._editors[1].label_text == "Старое"
        self._editors[0]._color = "#abcdef"
        self._editors[0]._sync_swatch()
        return SourceStatusColorsDialog.DialogCode.Accepted

    monkeypatch.setattr(SourceStatusColorsDialog, "exec", accept_exec)
    row._open_status_colors()
    assert row._status_colors["10"] == "#abcdef"
    assert row._status_colors["1"] == "#aabbcc"
    assert row._status_labels["10"] == "НАЗНАЧЕНО"
    widget._rows.remove(blank)
    widget.apply_status_highlights(settings)
    assert settings.source_status_highlights["m"].enabled is True
    assert settings.source_status_highlights["m"].colors["10"] == "#abcdef"
    assert settings.source_status_highlights["gone"].colors["9"] == "#010203"

    widget._rows.remove(row)
    widget.apply_status_highlights(settings)
    assert settings.source_status_highlights["m"].colors["1"] == "#aabbcc"
    assert "gone" in settings.source_status_highlights

    dialog = SourceModulesSettingsDialog(settings, store, host)
    qtbot.addWidget(dialog)
    card = dialog._modules_widget._rows[0]
    card.highlight_cb.setChecked(False)
    card._status_colors = {"10": "#ff00aa"}
    card._status_labels = {"10": "НАЗНАЧЕНО"}
    dialog._save()
    loaded = SettingsStore(store.path).load()
    assert loaded.source_status_highlights["m"].enabled is False
    assert loaded.source_status_highlights["m"].colors["10"] == "#ff00aa"
    assert loaded.source_status_highlights["m"].labels["10"] == "НАЗНАЧЕНО"
    assert loaded.source_status_highlights["gone"].colors["9"] == "#010203"
    assert (
        source_status_mark_color(loaded.source_status_highlights, "m", "10") is None
    )
    repo.close()


def test_workflow_status_colors_dialog_reset_pick_and_save(app_env, qtbot, monkeypatch):
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QColorDialog

    from taskmanager.domain import WORKFLOW_STATUS_LABELS
    from taskmanager.ui.settings_dialog import SettingsDialog, WorkflowStatusColorsDialog

    window, _service = app_env
    window.settings.workflow_status_colors = {"new": "#ff0000", "done": "#00ff00"}
    dialog = SettingsDialog(window.settings, window.settings_store, window)
    qtbot.addWidget(dialog)
    assert dialog.highlight_workflow_cb.text() == "Подсвечивать статусы работы"
    assert not dialog.highlight_workflow_cb.isChecked()
    assert dialog.workflow_status_colors_btn.text() == "Цвета статусов работы…"

    colors = WorkflowStatusColorsDialog(dialog._workflow_status_colors)
    qtbot.addWidget(colors)
    assert colors.windowTitle() == "Цвета статусов работы"
    assert [editor.label_text for editor in colors._editors] == list(
        WORKFLOW_STATUS_LABELS.values()
    )
    assert [editor.status_id for editor in colors._editors] == [
        status.value for status in WORKFLOW_STATUS_LABELS
    ]
    assert colors._editors[0].color == "#ff0000"
    colors._editors[0].reset_btn.click()
    assert colors._editors[0].color == ""
    assert "new" not in colors.collect()
    assert colors.collect()["done"] == "#00ff00"

    monkeypatch.setattr(QColorDialog, "getColor", lambda *_a, **_k: QColor("#112233"))
    colors._editors[1].swatch.click()
    assert colors._editors[1].color == "#112233"
    assert colors._editors[1]._picker_title == "Цвет статуса работы"

    def reject_exec(self):
        self._editors[2]._color = "#abcdef"
        return WorkflowStatusColorsDialog.DialogCode.Rejected

    monkeypatch.setattr(WorkflowStatusColorsDialog, "exec", reject_exec)
    dialog._open_workflow_status_colors()
    assert dialog._workflow_status_colors == {"new": "#ff0000", "done": "#00ff00"}

    def accept_exec(self):
        assert [editor.status_id for editor in self._editors] == [
            status.value for status in WORKFLOW_STATUS_LABELS
        ]
        self._editors[0]._color = ""
        self._editors[1]._color = "#112233"
        self._editors[1]._sync_swatch()
        return WorkflowStatusColorsDialog.DialogCode.Accepted

    monkeypatch.setattr(WorkflowStatusColorsDialog, "exec", accept_exec)
    dialog.highlight_workflow_cb.setChecked(True)
    dialog._open_workflow_status_colors()
    assert dialog._workflow_status_colors["in_progress"] == "#112233"
    assert "new" not in dialog._workflow_status_colors
    dialog._save()
    loaded = window.settings_store.load()
    assert loaded.highlight_workflow_statuses is True
    assert loaded.workflow_status_colors["in_progress"] == "#112233"
    assert loaded.workflow_status_colors["done"] == "#00ff00"
    assert "new" not in loaded.workflow_status_colors
    assert window.settings.highlight_workflow_statuses is True


def test_first_number_token_parses():
    from taskmanager.ui.main_window import _first_number_token

    assert _first_number_token("№123") == "123"
    assert _first_number_token("#456") == "456"
    assert _first_number_token("  789 ") == "789"
    assert _first_number_token("«42»") == "42"
    assert _first_number_token("") == ""
    assert _first_number_token("   ") == ""


def test_open_task_by_number_reveals_single_match(app_env, monkeypatch):
    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(project_id=project.id, number="123")
    )
    revealed: list[int] = []
    monkeypatch.setattr(window, "reveal_task", lambda tid: revealed.append(tid))
    window.open_task_by_number("№123")
    assert revealed == [task.id]


def test_open_task_by_number_picks_among_matches(app_env, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    window, service = app_env
    first = service.create_project("A")
    second = service.create_project("B")
    service.create_task(CreateTaskRequest(project_id=first.id, number="42"))
    other = service.create_task(CreateTaskRequest(project_id=second.id, number="42"))
    revealed: list[int] = []
    monkeypatch.setattr(window, "reveal_task", lambda tid: revealed.append(tid))
    monkeypatch.setattr(
        QInputDialog, "getItem", lambda *a, **k: ("B — №42", True)
    )
    window.open_task_by_number("42")
    assert revealed == [other.id]


def test_open_task_by_number_module_preview(app_env, monkeypatch):
    from types import SimpleNamespace

    from taskmanager.services.source_protocol import SourceDraft

    window, service = app_env
    service.create_project("P")

    class _Loaded:
        config = SimpleNamespace(module_id="razr")

    class _Host:
        def enabled_modules(self):
            return [_Loaded()]

        def get_item(self, module_id, external_id, *, run_network=None):
            return SourceDraft(
                external_id="777", number="777", description="**текст**", priority=5
            )

    window.source_host = _Host()
    previewed: list[tuple[str, str]] = []
    monkeypatch.setattr(
        window,
        "_preview_source_item",
        lambda mid, draft: previewed.append((mid, draft.number)),
    )
    window.open_task_by_number("777")
    assert previewed == [("razr", "777")]


def test_open_task_by_number_picks_one_source_module(app_env, monkeypatch):
    from types import SimpleNamespace

    from PySide6.QtWidgets import QInputDialog, QMessageBox

    from taskmanager.services.source_protocol import SourceDraft, SourceModuleError

    window, service = app_env
    service.create_project("P")
    calls: list[str] = []

    class _Host:
        def enabled_modules(self):
            return [
                SimpleNamespace(
                    config=SimpleNamespace(module_id="razr", display_name="Razr")
                ),
                SimpleNamespace(
                    config=SimpleNamespace(module_id="okdesk", display_name="")
                ),
            ]

        def get_item(self, module_id, external_id, *, run_network=None):
            calls.append(module_id)
            if module_id != "okdesk":
                raise SourceModuleError("не этот")
            return SourceDraft(
                external_id="777", number="777", description="текст", priority=5
            )

    window.source_host = _Host()
    previewed: list[str] = []
    asked: list[tuple] = []
    monkeypatch.setattr(
        window,
        "_preview_source_item",
        lambda mid, draft: previewed.append(mid),
    )

    def _choose_okdesk(*args, **kwargs):
        asked.append(args)
        return ("okdesk", True)

    monkeypatch.setattr(QInputDialog, "getItem", _choose_okdesk)
    window.open_task_by_number("777")
    assert calls == ["okdesk"]
    assert previewed == ["okdesk"]
    assert asked[0][1] == "Где искать заявку?"
    assert list(asked[0][3]) == ["Razr", "okdesk"]

    calls.clear()
    msgs: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "information", lambda *a, **k: msgs.append(a[2])
    )
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a, **k: ("Razr", True))
    window.open_task_by_number("777")
    assert calls == ["razr"]
    assert msgs and "не найдена" in msgs[0]

    calls.clear()
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a, **k: ("", False))
    window.open_task_by_number("777")
    assert calls == []
    assert previewed == ["okdesk"]


def test_open_task_by_number_not_found_message(app_env, monkeypatch):
    from types import SimpleNamespace

    from PySide6.QtWidgets import QMessageBox

    from taskmanager.services.source_protocol import SourceModuleError

    window, service = app_env
    project = service.create_project("P")
    service.create_task(CreateTaskRequest(project_id=project.id, number="1"))

    class _Loaded:
        config = SimpleNamespace(module_id="razr")

    class _Host:
        def enabled_modules(self):
            return [_Loaded()]

        def get_item(self, module_id, external_id, *, run_network=None):
            raise SourceModuleError("не найдено")

    window.source_host = _Host()
    msgs: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "information", lambda *a, **k: msgs.append(a[2])
    )
    window.open_task_by_number("999")
    assert msgs and "не найдена" in msgs[0]


def test_source_item_preview_dialog_add_button(qtbot):
    from types import SimpleNamespace

    from PySide6.QtWidgets import QDialogButtonBox

    from taskmanager.ui.main_window import _SourceItemPreviewDialog

    draft = SimpleNamespace(number="42", description="**описание** заявки")
    dialog = _SourceItemPreviewDialog(draft)
    qtbot.addWidget(dialog)
    assert dialog.windowTitle() == "Заявка из источника: 42"
    box = dialog.findChild(QDialogButtonBox)
    assert box is not None
    ok = box.button(QDialogButtonBox.StandardButton.Ok)
    assert ok is not None
    assert ok.text() == "Добавить"


def test_non_modal_editor_title_includes_number(app_env, qtbot):
    from taskmanager.ui.main_window import COL_COMMENT, COL_DESCRIPTION

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(project_id=project.id, number="123", description="d")
    )
    window.reload_projects()
    table = window.current_table()
    assert table is not None
    row = _row_for_number(table, "123")
    table.selectRow(row)

    window._edit_selected_rich_field(COL_DESCRIPTION)
    desc_key = (task.id, "description")
    assert desc_key in window._non_modal_editors
    desc_dialog = window._non_modal_editors[desc_key]
    qtbot.addWidget(desc_dialog)
    assert desc_dialog.windowTitle() == "Описание — №123"

    window._edit_selected_rich_field(COL_COMMENT)
    comment_key = (task.id, "comment")
    assert comment_key in window._non_modal_editors
    comment_dialog = window._non_modal_editors[comment_key]
    qtbot.addWidget(comment_dialog)
    assert comment_dialog.windowTitle() == "Комментарий — №123"


def test_open_task_tab_in_dropdown_mode_builds(app_env, qtbot):
    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN
    from taskmanager.ui.main_window import _TaskDetailTab

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(project_id=project.id, number="42", description="d")
    )
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    window._open_task_tab(task.id)

    assert window.tabs.count() == 2  # «Заявки» + вкладка задачи
    widget = window.tabs.widget(1)
    assert isinstance(widget, _TaskDetailTab)
    assert widget._task.id == task.id


def _open_tab_for_number(window, service, number: str):
    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN

    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    project = service.list_projects()[0]
    task = next(t for t in service.list_tasks(project.id) if t.number == number)
    window._open_task_tab(task.id)
    return task


def _detail_inner_tabs(window, index: int):
    from PySide6.QtWidgets import QTabWidget

    from taskmanager.ui.main_window import _TaskDetailTab

    widget = window.tabs.widget(index)
    assert isinstance(widget, _TaskDetailTab)
    inner = widget.findChild(QTabWidget)
    assert inner is not None
    return widget, inner


def test_task_detail_tab_has_inner_tabs(app_env, qtbot):
    from taskmanager.ui.main_window import _TaskDetailTab

    window, service = app_env
    service.create_project("P")
    service.create_task(
        CreateTaskRequest(
            project_id=service.list_projects()[0].id,
            number="7",
            description="описание",
            comment="комментарий",
            create_folder=False,
        )
    )
    _open_tab_for_number(window, service, "7")
    widget, inner = _detail_inner_tabs(window, 1)
    labels = [inner.tabText(i) for i in range(inner.count())]
    assert labels == ["Описание", "Комментарий", "История", "Ссылки", "Файлы", "События"]


def test_task_detail_tab_history_for_source_task(app_env, qtbot):
    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="S1",
            description="d",
            create_folder=False,
            source_module_id="m",
            external_id="1",
        )
    )
    service.repo.replace_history(
        task.id,
        [
            {
                "date": "01.01.2026",
                "user_name": "Иванов",
                "status_label": "В работе",
                "comment": "**Сделал**",
            }
        ],
    )
    _open_tab_for_number(window, service, "S1")
    widget, inner = _detail_inner_tabs(window, 1)
    history_index = 2
    assert inner.tabText(history_index) == "История"
    from PySide6.QtWidgets import QTextEdit

    browser = inner.widget(history_index).findChild(QTextEdit)
    assert browser is not None
    assert browser.isReadOnly()
    assert browser.image_preview_width == window.settings.image_preview_width
    assert "Иванов" in browser.toPlainText()
    assert "В работе" in browser.toPlainText()


def test_history_order_button_flips_without_rewriting(app_env, qtbot):
    from PySide6.QtWidgets import QPushButton, QTextEdit

    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="S2",
            description="d",
            create_folder=False,
            source_module_id="m",
            external_id="2",
        )
    )
    service.repo.replace_history(
        task.id,
        [
            {"date": "02.01.2026", "user_name": "Новый", "status_label": "", "comment": ""},
            {"date": "01.01.2026", "user_name": "Старый", "status_label": "", "comment": ""},
        ],
    )
    service.archive_task(task.id)
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    window._open_task_tab(task.id)
    _widget, inner = _detail_inner_tabs(window, 1)
    assert [inner.tabText(i) for i in range(inner.count())][-1] == "События"
    page = inner.widget(2)
    browser = page.findChild(QTextEdit)
    button = page.findChild(QPushButton)
    assert browser is not None and button is not None
    assert button.text() == "Сначала старые"
    plain = browser.toPlainText()
    assert plain.index("Новый") < plain.index("Старый")
    button.click()
    assert button.text() == "Сначала новые"
    plain = browser.toPlainText()
    assert plain.index("Старый") < plain.index("Новый")
    stored = service.repo.list_history(task.id)
    assert [row["user_name"] for row in stored] == ["Новый", "Старый"]


def test_task_detail_tab_placeholders_for_plain_task(app_env, qtbot):
    from PySide6.QtWidgets import QLabel

    window, service = app_env
    project = service.create_project("P")
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="9",
            description="d",
            create_folder=False,
        )
    )
    _open_tab_for_number(window, service, "9")
    widget, inner = _detail_inner_tabs(window, 1)
    history_page = inner.widget(2)
    assert history_page.findChild(QLabel).text() == (
        "История доступна только у заявок с источником"
    )
    files_page = inner.widget(4)
    assert files_page.findChild(QLabel).text() == "Нет файлов источника"


def test_task_detail_tab_files_open_with_default_program(app_env, qtbot, monkeypatch):
    from PySide6.QtWidgets import QPushButton

    from taskmanager.infrastructure.filesystem import source_files_dir
    from taskmanager.ui import main_window as mw

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="F1",
            description="d",
            create_folder=True,
        )
    )
    files_dir = source_files_dir(service.task_folder_path(task.id))
    files_dir.mkdir(parents=True, exist_ok=True)
    (files_dir / "file.txt").write_text("x", encoding="utf-8")

    opened: list[str] = []
    folders: list[str] = []
    monkeypatch.setattr(mw, "open_file", lambda path: opened.append(str(path)))
    monkeypatch.setattr(mw, "open_target", lambda target: folders.append(str(target)))

    _open_tab_for_number(window, service, "F1")
    widget, inner = _detail_inner_tabs(window, 1)
    files_page = inner.widget(4)
    from PySide6.QtWidgets import QListWidget

    file_list = files_page.findChild(QListWidget)
    assert file_list is not None
    file_list.setCurrentRow(0)
    button = files_page.findChild(QPushButton)
    assert button is not None and button.text() == "Открыть папку"
    button.click()
    assert opened == []
    assert folders == [str(files_dir)]
    file_list.itemDoubleClicked.emit(file_list.item(0))
    assert opened == [str(files_dir / "file.txt")]


def test_open_selected_in_tabs_opens_multiple(app_env, qtbot):
    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN

    window, service = app_env
    project = service.create_project("P")
    a = service.create_task(
        CreateTaskRequest(project_id=project.id, number="1", create_folder=False)
    )
    b = service.create_task(
        CreateTaskRequest(project_id=project.id, number="2", create_folder=False)
    )
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    table = window.current_table()
    assert table is not None
    _select_rows(table, [_row_for_number(table, "1"), _row_for_number(table, "2")])
    window._open_selected_in_tabs()
    assert window.tabs.count() == 3  # «Заявки» + 2 задачи
    opened_ids = [
        window.tabs.tabBar().tabData(i) for i in range(1, window.tabs.count())
    ]
    assert set(opened_ids) == {a.id, b.id}


def test_close_task_tabs_variants(app_env, qtbot):
    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN

    window, service = app_env
    project = service.create_project("P")
    for n in ("1", "2", "3", "4"):
        service.create_task(
            CreateTaskRequest(project_id=project.id, number=n, create_folder=False)
        )
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    ids = [t.id for t in service.list_tasks(project.id) if t.number in {"1", "2", "3", "4"}]

    # close all to the right of tab 2 (indices 3, 4 removed)
    for tid in ids:
        window._open_task_tab(tid)
    window.tabs.setCurrentIndex(2)
    window._close_task_tabs(right=True)
    assert window.tabs.count() == 3

    # close all to the left of tab 3 (indices 1, 2 removed; «Заявки» stays)
    for tid in ids:
        window._open_task_tab(tid)
    window.tabs.setCurrentIndex(3)
    window._close_task_tabs(left=True)
    assert window.tabs.count() == 3

    # close all except current (tab 2)
    for tid in ids:
        window._open_task_tab(tid)
    window.tabs.setCurrentIndex(2)
    window._close_task_tabs(keep_current=True)
    assert window.tabs.count() == 2  # «Заявки» + текущая
    assert window.tabs.tabBar().tabData(1) == ids[3]

    for tid in ids:
        window._open_task_tab(tid)
    window._close_task_tabs()
    assert window.tabs.count() == 1
    assert window.tabs.tabText(0) == "Заявки"


def _menu_labels(menu) -> list[str]:
    return [action.text() for action in menu.actions()]


def test_close_all_menu_and_cancel(app_env, qtbot, monkeypatch):
    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN
    from taskmanager.ui.main_window import _EmbeddedFieldEditor

    window, service = app_env
    project = service.create_project("P")
    tasks = [
        service.create_task(
            CreateTaskRequest(
                project_id=project.id,
                number=number,
                description="текст",
                create_folder=False,
            )
        )
        for number in ("1", "2", "3")
    ]
    window.reload_projects()
    assert "Закрыть все" not in _menu_labels(window._tab_context_menu(0))

    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    for task in tasks:
        window._open_task_tab(task.id)
    assert "Закрыть все" in _menu_labels(window._tab_context_menu(0))
    task_menu = _menu_labels(window._tab_context_menu(1))
    assert "Закрыть вкладку" in task_menu
    assert "Закрыть все" in task_menu

    middle = window.tabs.widget(2)
    editor = middle.findChild(_EmbeddedFieldEditor)
    assert editor is not None
    editor.editor.set_markdown_mode(True)
    editor.editor.source_edit.setPlainText("правка")
    assert middle.is_dirty()
    monkeypatch.setattr(window, "_ask_save_discard_or_cancel", lambda: "cancel")
    window._close_task_tabs()
    assert window.tabs.count() == 3  # «Заявки» + две: отмена на средней остановила первую
    assert window.tabs.tabBar().tabData(2) == tasks[1].id
    monkeypatch.setattr(window, "_ask_save_discard_or_cancel", lambda: "discard")
    window._close_task_tabs()
    assert window.tabs.count() == 1


def test_refresh_task_tab_updates_snapshot(app_env, qtbot):
    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN
    from taskmanager.services.task_service import UpdateTaskRequest

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id, number="R1", description="старое", create_folder=False
        )
    )
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    window._open_task_tab(task.id)
    old_widget = window.tabs.widget(1)
    assert old_widget._task.description == "старое"

    service.update_task(task.id, UpdateTaskRequest(description="новое"))
    window._refresh_task_tab(task.id)
    new_widget = window.tabs.widget(1)
    assert new_widget is not old_widget
    assert new_widget._task.description == "новое"
    assert window.tabs.tabBar().tabData(1) == task.id


def test_task_detail_tab_embeds_editors(app_env, qtbot):
    from PySide6.QtWidgets import QPushButton

    from taskmanager.ui.main_window import _EmbeddedFieldEditor
    from taskmanager.ui.markdown_editor import MarkdownEditor

    window, service = app_env
    project = service.create_project("P")
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="9",
            description="описание",
            comment="комментарий",
            create_folder=False,
        )
    )
    _open_tab_for_number(window, service, "9")
    widget, inner = _detail_inner_tabs(window, 1)
    desc_page = inner.widget(0)
    comment_page = inner.widget(1)
    assert isinstance(desc_page, _EmbeddedFieldEditor)
    assert isinstance(comment_page, _EmbeddedFieldEditor)
    assert isinstance(desc_page.editor, MarkdownEditor)
    assert isinstance(comment_page.editor, MarkdownEditor)
    # «Изменить» кнопки больше нет
    texts = {b.text() for b in widget.findChildren(QPushButton)}
    assert "Изменить" not in texts


def test_task_detail_tab_embedded_editor_saves(app_env, qtbot):
    from PySide6.QtWidgets import QTabWidget

    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN
    from taskmanager.ui.main_window import COL_DESCRIPTION, _EmbeddedFieldEditor

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="E1",
            description="старое",
            create_folder=False,
        )
    )
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    window._open_task_tab(task.id)

    widget = window.tabs.widget(1)
    inner = widget.findChild(QTabWidget)
    desc_page = inner.widget(0)
    assert isinstance(desc_page, _EmbeddedFieldEditor)
    assert not desc_page.save_btn.isEnabled()

    desc_page.editor.set_markdown_mode(True)
    desc_page.editor.source_edit.setPlainText("новое описание")
    assert desc_page.save_btn.isEnabled()
    desc_page.save_btn.click()

    assert service.get_task(task.id).description == "новое описание"
    table = window.current_table()
    assert table is not None
    row = _row_for_number(table, "E1")
    assert table.item(row, COL_DESCRIPTION).text() == "новое описание"
    assert not desc_page.save_btn.isEnabled()


def test_active_task_ids_uses_open_tab(app_env, qtbot):
    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(project_id=project.id, number="1", create_folder=False)
    )
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    window._open_task_tab(task.id)

    assert window.tabs.currentIndex() == 1
    assert window._active_task_ids() == [task.id]
    assert window._active_task_id() == task.id

    # «Заявки» list tab with no selection -> empty active set
    window.tabs.setCurrentIndex(0)
    assert window._active_task_ids() == []


def test_task_tab_dirty_indicator_and_revert(app_env, qtbot):
    from PySide6.QtWidgets import QTabWidget

    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN
    from taskmanager.ui.main_window import _EmbeddedFieldEditor

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id, number="1", description="старое", create_folder=False
        )
    )
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    window._open_task_tab(task.id)

    assert window.tabs.tabText(1) == "№1"

    widget = window.tabs.widget(1)
    inner = widget.findChild(QTabWidget)
    desc_page = inner.widget(0)
    assert isinstance(desc_page, _EmbeddedFieldEditor)
    assert not desc_page.is_dirty()
    assert not window._has_dirty_task_tab()

    desc_page.editor.set_markdown_mode(True)
    desc_page.editor.source_edit.setPlainText("новое описание")

    assert desc_page.is_dirty()
    assert window.tabs.tabText(1) == "№1 *"
    assert window._has_dirty_task_tab()

    desc_page.revert_btn.click()

    assert not desc_page.is_dirty()
    assert window.tabs.tabText(1) == "№1"
    assert not window._has_dirty_task_tab()
    assert service.get_task(task.id).description == "старое"


def test_task_tab_label_includes_other_project(app_env, qtbot):
    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN

    window, service = app_env
    a = service.create_project("Проект А")
    b = service.create_project("Проект Б")
    task = service.create_task(
        CreateTaskRequest(project_id=b.id, number="7", create_folder=False)
    )
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    window._open_task_tab(task.id)

    assert window.tabs.tabText(1) == "№7 · Проект Б"

    window.project_combo.setCurrentIndex(window.project_combo.findData(b.id))
    assert window.tabs.tabText(1) == "№7"


def test_refresh_action_single_vs_bulk(app_env, qtbot):
    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN

    window, service = app_env
    project = service.create_project("P")
    source_task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="S",
            create_folder=False,
            source_module_id="m",
            external_id="1",
        )
    )
    plain_task = service.create_task(
        CreateTaskRequest(project_id=project.id, number="P", create_folder=False)
    )
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()

    # list tab -> bulk label
    assert window.act_refresh_all_source.text() == "Обновить все…"

    # open source task tab -> single label, enabled
    window._open_task_tab(source_task.id)
    assert window.act_refresh_all_source.text() == "Обновить"
    assert window.act_refresh_all_source.isEnabled()

    # open plain (no source) task tab -> single label, disabled
    window._open_task_tab(plain_task.id)
    assert window.act_refresh_all_source.text() == "Обновить"
    assert not window.act_refresh_all_source.isEnabled()


def test_selection_counter_hidden_on_task_tab(app_env, qtbot):
    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(project_id=project.id, number="1", create_folder=False)
    )
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()

    window.tabs.setCurrentIndex(0)
    assert window._selection_count.text() == "Заявок: 1"

    window._open_task_tab(task.id)
    assert window._selection_count.text() == ""


def test_close_dirty_tab_prompts(app_env, qtbot, monkeypatch):
    from PySide6.QtWidgets import QTabWidget

    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN
    from taskmanager.ui.main_window import _EmbeddedFieldEditor

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id, number="1", description="старое", create_folder=False
        )
    )
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    window._open_task_tab(task.id)

    widget = window.tabs.widget(1)
    inner = widget.findChild(QTabWidget)
    desc_page = inner.widget(0)
    assert isinstance(desc_page, _EmbeddedFieldEditor)
    desc_page.editor.set_markdown_mode(True)
    desc_page.editor.source_edit.setPlainText("новое")
    assert desc_page.is_dirty()

    answers = ["cancel"]
    monkeypatch.setattr(
        window, "_ask_save_discard_or_cancel", lambda: answers.pop(0)
    )
    window._on_task_tab_close_requested(1)
    assert window.tabs.count() == 2  # отмена -> вкладка осталась

    answers = ["discard"]
    window._on_task_tab_close_requested(1)
    assert window.tabs.count() == 1  # не сохранять -> вкладка закрыта


def test_opening_tab_does_not_mark_dirty_or_write(app_env, qtbot):
    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN

    window, service = app_env
    project = service.create_project("P")
    stored = "первая\n\nвторая"
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="1",
            description=stored,
            comment=stored,
            create_folder=False,
        )
    )
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    window._open_task_tab(task.id)

    assert window.tabs.tabText(1) == "№1"
    assert not window.tabs.widget(1).is_dirty()
    fresh = service.get_task(task.id)
    assert fresh.description == stored
    assert fresh.comment == stored


def test_source_description_is_readonly_and_copyable(app_env, qtbot):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QTextCursor
    from PySide6.QtWidgets import QApplication, QPushButton

    from taskmanager.ui.main_window import _EmbeddedFieldEditor
    from taskmanager.ui.markdown_editor import MarkdownEditor

    window, service = app_env
    project = service.create_project("P")
    service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="S1",
            description="текст источника",
            comment="заметка",
            create_folder=False,
            source_module_id="m",
            external_id="1",
        )
    )
    _open_tab_for_number(window, service, "S1")
    widget, inner = _detail_inner_tabs(window, 1)
    description = inner.widget(0)
    comment = inner.widget(1)
    assert isinstance(description, MarkdownEditor)
    assert description.text_edit.isReadOnly()
    assert description.source_edit.isReadOnly()
    assert not description.toolbar.isVisible()
    assert description.mode_combo.isEnabled()
    assert description.text_edit._open_task_callback is not None
    assert isinstance(comment, _EmbeddedFieldEditor)
    assert "Сохранить" not in {b.text() for b in description.findChildren(QPushButton)}
    assert "Отменить изменения" not in {
        b.text() for b in description.findChildren(QPushButton)
    }
    assert not widget.is_dirty()
    cursor = description.text_edit.textCursor()
    cursor.select(QTextCursor.SelectionType.Document)
    description.text_edit.setTextCursor(cursor)
    description.text_edit.copy()
    assert "текст источника" in QApplication.clipboard().text()

    description.set_markdown_mode(True)
    assert description.source_edit.toPlainText() == "текст источника"
    source_cursor = description.source_edit.textCursor()
    source_cursor.select(QTextCursor.SelectionType.Document)
    description.source_edit.setTextCursor(source_cursor)
    description.source_edit.copy()
    assert QApplication.clipboard().text() == "текст источника"
    qtbot.keyClick(description.source_edit, Qt.Key.Key_X)
    assert description.source_edit.toPlainText() == "текст источника"
    description.set_markdown_mode(False)
    qtbot.keyClick(description.text_edit, Qt.Key.Key_Y)
    assert description.markdown == "текст источника"

    comment.editor.set_markdown_mode(True)
    comment.editor.source_edit.setPlainText("новая заметка")
    assert widget.is_dirty()
    assert comment.save_btn.isEnabled()
    comment.save_btn.click()
    fresh = service.get_task(widget._task.id)
    assert fresh.description == "текст источника"
    assert fresh.comment == "новая заметка"


def test_links_open_add_rename_delete(app_env, qtbot, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QInputDialog, QListWidget, QPushButton

    from taskmanager.ui import main_window as mw

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="L1",
            create_folder=False,
            links=[("Документ", "https://example.com/a")],
        )
    )
    opened: list[str] = []
    monkeypatch.setattr(window, "_open_link", lambda target: opened.append(target))
    window.settings.project_display_mode = "dropdown"
    window.reload_projects()
    window._open_task_tab(task.id)
    _widget, inner = _detail_inner_tabs(window, 1)
    page = inner.widget(3)
    link_list = page.findChild(QListWidget)
    assert link_list is not None and link_list.count() == 1
    link_list.itemClicked.emit(link_list.item(0))
    assert opened == []
    link_list.itemDoubleClicked.emit(link_list.item(0))
    assert opened == ["https://example.com/a"]

    monkeypatch.setattr(
        mw, "_ask_link_pair", lambda _parent: ("Ещё", "https://example.com/b")
    )
    add = next(b for b in page.findChildren(QPushButton) if b.text() == "Добавить")
    add.click()
    names = {link.name for link in service.get_task(task.id).links}
    assert names == {"Документ", "Ещё"}

    def select_named(name: str) -> None:
        for row in range(link_list.count()):
            item = link_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole)[0] == name:
                link_list.setCurrentItem(item)
                return
        raise AssertionError(name)

    select_named("Документ")
    monkeypatch.setattr(
        QInputDialog, "getText", lambda *args, **kwargs: ("Переименовано", True)
    )
    rename = next(
        b for b in page.findChildren(QPushButton) if b.text() == "Переименовать"
    )
    rename.click()
    renamed = {
        (link.name, link.target) for link in service.get_task(task.id).links
    }
    assert renamed == {
        ("Переименовано", "https://example.com/a"),
        ("Ещё", "https://example.com/b"),
    }

    select_named("Ещё")
    delete = next(b for b in page.findChildren(QPushButton) if b.text() == "Удалить")
    delete.click()
    left = {(link.name, link.target) for link in service.get_task(task.id).links}
    assert left == {("Переименовано", "https://example.com/a")}


def test_events_page_create_and_double_click(app_env, qtbot, monkeypatch):
    from datetime import date, time

    from PySide6.QtWidgets import QListWidget, QPushButton

    from taskmanager.domain import ReminderRule
    from taskmanager.ui import main_window as mw

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(project_id=project.id, number="E1", create_folder=False)
    )
    series = service.create_reminder(
        task.id,
        text="пинг",
        time_of_day=time(9, 0),
        rule=ReminderRule.ONCE,
        once_date=date(2026, 8, 10),
    )
    seen: list[int | None] = []

    class _Stop(mw.ReminderEditDialog):
        def exec(self):  # type: ignore[override]
            seen.append(self._series_id)
            return mw.ReminderEditDialog.DialogCode.Rejected

    monkeypatch.setattr(mw, "ReminderEditDialog", _Stop)
    window.settings.project_display_mode = "dropdown"
    window.reload_projects()
    window._open_task_tab(task.id)
    _widget, inner = _detail_inner_tabs(window, 1)
    page = inner.widget(5)
    create = next(b for b in page.findChildren(QPushButton) if b.text() == "Создать")
    create.click()
    assert seen == [None]
    event_list = page.findChild(QListWidget)
    assert event_list is not None and event_list.count() == 1
    event_list.itemDoubleClicked.emit(event_list.item(0))
    assert seen == [None, series.id]


def test_events_page_delete_confirms_like_the_dialog(app_env, qtbot, monkeypatch):
    from datetime import date, time

    from PySide6.QtWidgets import QListWidget, QMessageBox, QPushButton

    from taskmanager.domain import ReminderRule

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(project_id=project.id, number="E2", create_folder=False)
    )
    service.create_reminder(
        task.id,
        text="пинг",
        time_of_day=time(9, 0),
        rule=ReminderRule.ONCE,
        once_date=date(2026, 8, 10),
    )
    _open_tab_for_number(window, service, "E2")
    _widget, inner = _detail_inner_tabs(window, 1)
    page = inner.widget(5)
    delete = next(
        b for b in page.findChildren(QPushButton) if b.text() == "Удалить событие"
    )
    infos: list[str] = []
    questions: list[str] = []
    answers = [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(
        QMessageBox, "information", lambda *args, **kwargs: infos.append(args[2])
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: questions.append(args[2]) or answers.pop(0),
    )
    delete.click()
    assert infos == ["Выберите событие"]
    assert questions == []
    assert len(service.list_reminders(task.id)) == 1

    event_list = page.findChild(QListWidget)
    assert event_list is not None
    event_list.setCurrentRow(0)
    delete.click()
    assert questions == ["Удалить событие?"]
    assert len(service.list_reminders(task.id)) == 1
    delete.click()
    assert service.list_reminders(task.id) == []
    assert event_list.count() == 0


def _button_row_labels(page) -> list[str]:
    layout = page.layout()
    assert layout is not None
    row = layout.itemAt(layout.count() - 1).layout()
    assert row is not None
    labels = []
    for index in range(row.count()):
        widget = row.itemAt(index).widget()
        if widget is not None:
            labels.append(widget.text())
    return labels


def test_list_page_buttons_sit_under_the_list(app_env, qtbot):
    from PySide6.QtWidgets import QListWidget

    from taskmanager.infrastructure.filesystem import source_files_dir

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,
            number="B1",
            create_folder=True,
            links=[("Документ", "https://example.com")],
        )
    )
    files_dir = source_files_dir(service.task_folder_path(task.id))
    files_dir.mkdir(parents=True, exist_ok=True)
    (files_dir / "file.txt").write_text("x", encoding="utf-8")
    _open_tab_for_number(window, service, "B1")
    _widget, inner = _detail_inner_tabs(window, 1)

    links = inner.widget(3)
    files = inner.widget(4)
    events = inner.widget(5)
    for page in (events, links, files):
        assert isinstance(page.layout().itemAt(0).widget(), QListWidget)
    assert _button_row_labels(events) == ["Создать", "Удалить событие"]
    assert _button_row_labels(links) == ["Добавить", "Переименовать", "Удалить"]
    assert _button_row_labels(files) == ["Открыть папку"]


def test_file_without_program_asks_once(app_env, qtbot, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QListWidget, QMessageBox

    from taskmanager.infrastructure.filesystem import source_files_dir
    from taskmanager.infrastructure.platform_open import (
        NoDefaultProgramError,
        PlatformOpenError,
    )
    from taskmanager.ui import main_window as mw

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id, number="F2", description="d", create_folder=True
        )
    )
    files_dir = source_files_dir(service.task_folder_path(task.id))
    files_dir.mkdir(parents=True, exist_ok=True)
    (files_dir / "file.bin").write_bytes(b"x")

    def missing(_path):
        raise NoDefaultProgramError("нет программы")

    launched: list[tuple[str, str]] = []
    monkeypatch.setattr(mw, "open_file", missing)
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        lambda *args, **kwargs: ("/usr/bin/custom", ""),
    )
    monkeypatch.setattr(
        mw,
        "open_with_program",
        lambda program, path: launched.append((program, str(path))),
    )
    _open_tab_for_number(window, service, "F2")
    _widget, inner = _detail_inner_tabs(window, 1)
    page = inner.widget(4)
    file_list = page.findChild(QListWidget)
    assert file_list is not None
    file_list.setCurrentRow(0)
    file_list.itemDoubleClicked.emit(file_list.item(0))
    assert launched == [("/usr/bin/custom", str(files_dir / "file.bin"))]

    def other(_path):
        raise PlatformOpenError("диск недоступен")

    shown: list[str] = []
    monkeypatch.setattr(mw, "open_file", other)
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("asked")),
    )
    monkeypatch.setattr(
        QMessageBox, "warning", lambda *args, **kwargs: shown.append(str(args))
    )
    file_list.itemDoubleClicked.emit(file_list.item(0))
    assert shown
    assert "диск недоступен" in shown[0]


def test_archive_dropdown_opens_readonly_tab(app_env, qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox, QPushButton

    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(project_id=project.id, number="A1", create_folder=False)
    )
    service.archive_task(task.id)
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    window.archive_cb.setChecked(True)
    table = window.current_table()
    assert table is not None
    row = _row_for_number(table, "A1")
    table.selectRow(row)
    messages: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda *args, **kwargs: messages.append(str(args)),
    )
    window._on_table_double_clicked(table.model().index(row, 0))
    assert messages == []
    assert window.tabs.count() == 2
    widget = window.tabs.widget(1)
    assert widget._read_only
    labels = {b.text() for b in widget.findChildren(QPushButton)}
    assert "Сохранить" not in labels
    assert "Создать" not in labels
    assert "Удалить событие" not in labels
    assert "Добавить" not in labels


def test_archive_project_tabs_double_click_opens_nothing(app_env, qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(project_id=project.id, number="A2", create_folder=False)
    )
    service.archive_task(task.id)
    window.reload_projects()
    window.archive_cb.setChecked(True)
    table = window.current_table()
    assert table is not None
    row = _row_for_number(table, "A2")
    table.selectRow(row)
    messages: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda *args, **kwargs: messages.append(str(args)),
    )
    before = window.tabs.count()
    window._on_table_double_clicked(table.model().index(row, 1))
    assert messages == []
    assert window.tabs.count() == before


def test_number_click_copies_and_selection_does_not(app_env, qtbot):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication

    from taskmanager.services.settings_service import PROJECT_DISPLAY_DROPDOWN
    from taskmanager.ui.main_window import _TaskNumberLabel

    window, service = app_env
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(project_id=project.id, number="42", create_folder=False)
    )
    window.settings.project_display_mode = PROJECT_DISPLAY_DROPDOWN
    window.reload_projects()
    window._open_task_tab(task.id)
    label = window.tabs.widget(1).findChild(_TaskNumberLabel)
    assert label is not None
    flags = label.textInteractionFlags()
    assert flags & Qt.TextInteractionFlag.TextSelectableByMouse
    QApplication.clipboard().setText("")
    qtbot.mouseClick(label, Qt.MouseButton.LeftButton)
    assert QApplication.clipboard().text() == "42"
    assert window.statusBar().currentMessage() == "Номер скопирован"

    label.setSelection(1, 2)
    assert label.hasSelectedText()
    QApplication.clipboard().setText("keep")
    pos = QPointF(4, 4)
    event = QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        pos,
        QPointF(label.mapToGlobal(pos.toPoint())),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    label.mouseReleaseEvent(event)
    assert QApplication.clipboard().text() == "keep"
    assert label.selectedText()

