"""Settings UI for Source modules: enable, GitHub URL, credentials, install zip."""

from __future__ import annotations

import logging

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from taskmanager.services.module_install import fetch_latest_module_release
from taskmanager.services.settings_service import (
    Settings,
    SourceModuleConfig,
    SourceStatusHighlight,
)
from taskmanager.services.source_host import SourceHost
from taskmanager.services.source_protocol import (
    AUTH_LABELS,
    AUTH_PASSWORD,
    AUTH_TOKEN,
    SourceModuleError,
)

logger = logging.getLogger(__name__)

HINT_TEXT = (
    "Модули источников — опциональные плагины (zip в папке modules/). "
    "Без модулей локально созданные заявки работают как обычно; "
    "импорт и обновление из источника недоступны."
)


class SourceModulesSettingsWidget(QWidget):
    """Embeddable panel for module enable / install / credentials."""

    def __init__(
        self,
        source_host: SourceHost | None,
        parent=None,
        *,
        settings: Settings | None = None,
    ) -> None:
        super().__init__(parent)
        self._host = source_host
        self._settings = settings
        self._rows: list[_ModuleRow] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._list_host = QVBoxLayout()
        layout.addLayout(self._list_host)

        add_row = QHBoxLayout()
        add_btn = QPushButton("Добавить модуль…")
        add_btn.setObjectName("secondaryButton")
        add_btn.clicked.connect(self._add_blank)
        add_row.addWidget(add_btn)
        add_row.addStretch()
        layout.addLayout(add_row)

        self.reload_from_host()

    def reload_from_host(self) -> None:
        while self._list_host.count():
            item = self._list_host.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._rows.clear()

        rows: list[tuple[SourceModuleConfig, tuple[str, ...]]] = []
        if self._host is not None:
            seen: set[str] = set()
            for loaded in self._host.list_loaded():
                cfg = loaded.config
                key = cfg.module_id or cfg.github_repo or id(cfg)
                if str(key) in seen:
                    continue
                seen.add(str(key))
                methods = (
                    loaded.manifest.auth_methods
                    if loaded.manifest is not None
                    else (AUTH_PASSWORD,)
                )
                rows.append((cfg, methods))
        for cfg, methods in rows:
            self._add_row(cfg, auth_methods=methods)

    def _add_blank(self) -> None:
        self._add_row(SourceModuleConfig(), auth_methods=(AUTH_PASSWORD,))

    def _add_row(
        self, cfg: SourceModuleConfig, *, auth_methods: tuple[str, ...] = (AUTH_PASSWORD,)
    ) -> None:
        row = _ModuleRow(
            cfg,
            host=self._host,
            settings=self._settings,
            auth_methods=auth_methods,
            parent=self,
        )
        row.deleted.connect(self._on_row_deleted)
        self._rows.append(row)
        self._list_host.addWidget(row)

    def _on_row_deleted(self, row: "_ModuleRow") -> None:
        if row in self._rows:
            self._rows.remove(row)
        self._list_host.removeWidget(row)
        row.deleteLater()

    def collect_configs(self) -> list[SourceModuleConfig]:
        return [row.to_config() for row in self._rows]

    def persist_credentials(self) -> None:
        if self._host is None:
            return
        for row in self._rows:
            row.save_credentials_if_needed(self._host)

    def apply_status_highlights(self, settings: Settings) -> None:
        """Write each card's status colors. Modules not on the form are kept."""
        for row in self._rows:
            row.write_status_highlight(settings)


class _ModuleRow(QGroupBox):
    deleted = Signal(object)

    def __init__(
        self,
        cfg: SourceModuleConfig,
        *,
        host: SourceHost | None,
        settings: Settings | None = None,
        auth_methods: tuple[str, ...] = (AUTH_PASSWORD,),
        parent=None,
    ) -> None:
        title = cfg.display_name or cfg.module_id or "Модуль источника"
        super().__init__(title, parent)
        self._host = host
        self._settings = settings
        self._module_id = cfg.module_id
        self._display_name = cfg.display_name
        self._update_asset_name = cfg.update_asset_name
        self._update_asset_pattern = cfg.update_asset_pattern
        self._auth_methods = auth_methods or (AUTH_PASSWORD,)
        self._password_dirty = False
        self._highlight_module_id: str | None = None
        self._status_colors: dict[str, str] = {}
        self._status_labels: dict[str, str] = {}

        form = QFormLayout(self)

        self.enabled_cb = QCheckBox("Включён")
        self.enabled_cb.setChecked(cfg.enabled)
        form.addRow(self.enabled_cb)

        highlight_row = QHBoxLayout()
        self.highlight_cb = QCheckBox("Подсвечивать статусы")
        self.highlight_cb.setChecked(False)
        self.status_colors_btn = QPushButton("Цвета статусов…")
        self.status_colors_btn.setObjectName("secondaryButton")
        self.status_colors_btn.setAutoDefault(False)
        self.status_colors_btn.clicked.connect(self._open_status_colors)
        highlight_row.addWidget(self.highlight_cb)
        highlight_row.addWidget(self.status_colors_btn)
        highlight_row.addStretch()
        form.addRow(highlight_row)

        self.github_edit = QLineEdit(cfg.github_repo)
        self.github_edit.setPlaceholderText("https://github.com/owner/repo")
        form.addRow("GitHub репозиторий", self.github_edit)

        self.id_label = QLabel(cfg.module_id or "—")
        form.addRow("ID", self.id_label)

        self.version_label = QLabel(cfg.installed_version or "не установлен")
        form.addRow("Версия", self.version_label)

        self.auth_combo = QComboBox()
        for method in self._auth_methods:
            self.auth_combo.addItem(AUTH_LABELS.get(method, method), method)
        if self.auth_combo.count() == 0:
            self.auth_combo.addItem(AUTH_LABELS[AUTH_PASSWORD], AUTH_PASSWORD)
        current_idx = self.auth_combo.findData(cfg.auth_method)
        self.auth_combo.setCurrentIndex(current_idx if current_idx >= 0 else 0)
        self.auth_combo.currentIndexChanged.connect(self._on_auth_method_changed)
        form.addRow("Способ авторизации", self.auth_combo)

        self.login_edit = QLineEdit(cfg.login)
        form.addRow("Логин", self.login_edit)

        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("••••••••")
        self.password_edit.textChanged.connect(self._on_secret_changed)
        form.addRow("Пароль", self.password_edit)

        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText("••••••••")
        self.token_edit.textChanged.connect(self._on_secret_changed)
        form.addRow("Токен", self.token_edit)

        auth_row = QHBoxLayout()
        self.auth_check_btn = QPushButton("Проверить вход")
        self.auth_check_btn.setObjectName("secondaryButton")
        self.auth_check_btn.clicked.connect(self._check_login)
        self.auth_status = QLabel("")
        self.auth_status.setStyleSheet("color: #64748b;")
        auth_row.addWidget(self.auth_check_btn)
        auth_row.addWidget(self.auth_status, stretch=1)
        form.addRow(auth_row)

        btn_row = QHBoxLayout()
        check_btn = QPushButton("Проверить релиз…")
        check_btn.setObjectName("secondaryButton")
        check_btn.clicked.connect(self._check_release)
        install_btn = QPushButton("Скачать / обновить zip")
        install_btn.clicked.connect(self._install)
        delete_btn = QPushButton("Удалить")
        delete_btn.setObjectName("secondaryButton")
        delete_btn.clicked.connect(self._delete)
        btn_row.addWidget(check_btn)
        btn_row.addWidget(install_btn)
        btn_row.addWidget(delete_btn)
        btn_row.addStretch()
        form.addRow(btn_row)

        if host is not None and cfg.module_id:
            try:
                creds = host.get_credentials(cfg.module_id)
            except SourceModuleError:
                creds = None
            if creds is not None:
                if self._current_auth_method() == AUTH_TOKEN:
                    self.token_edit.setText(creds[1])
                else:
                    self.login_edit.setText(creds[0])
        self._load_highlight(self._module_id)
        self._on_auth_method_changed()

    def _load_highlight(self, module_id: str) -> None:
        mid = (module_id or "").strip()
        if mid and mid == self._highlight_module_id:
            self._sync_status_color_controls()
            return
        entry = SourceStatusHighlight()
        if self._settings is not None and mid:
            stored = self._settings.source_status_highlights.get(mid)
            if stored is not None:
                entry = stored
        self._highlight_module_id = mid
        self._status_colors = dict(entry.colors)
        self._status_labels = dict(entry.labels)
        self.highlight_cb.setChecked(bool(mid) and entry.enabled)
        self._sync_status_color_controls()

    def _sync_status_color_controls(self) -> None:
        has_id = bool((self._module_id or "").strip())
        self.highlight_cb.setEnabled(has_id)
        self.status_colors_btn.setEnabled(has_id)
        self.status_colors_btn.setToolTip(
            "" if has_id else "Сначала установите модуль"
        )

    def write_status_highlight(self, settings: Settings) -> None:
        mid = (self._module_id or "").strip()
        if not mid:
            return
        colors = {
            status_id: color
            for status_id, color in self._status_colors.items()
            if color
        }
        labels = {
            status_id: label
            for status_id, label in self._status_labels.items()
            if str(label).strip()
        }
        enabled = self.highlight_cb.isChecked()
        if not enabled and not colors and not labels:
            settings.source_status_highlights.pop(mid, None)
            return
        settings.source_status_highlights[mid] = SourceStatusHighlight(
            enabled=enabled,
            colors=colors,
            labels=labels,
        )

    def _open_status_colors(self) -> None:
        module_id = (self._module_id or "").strip()
        if not module_id:
            return
        catalog: list[tuple[str, str]] = []
        unavailable = True
        if self._host is not None:
            try:
                statuses, error = self._host.status_catalog(module_id)
            except Exception:
                logger.exception("status catalog failed module=%s", module_id)
                statuses, error = [], "Свежий список статусов недоступен."
            unavailable = error is not None
            catalog = [(item.id, item.label) for item in statuses]
        from taskmanager.ui.source_modules_dialog import (
            SourceStatusColorsDialog,
            status_color_rows,
        )

        dialog = SourceStatusColorsDialog(
            status_color_rows(catalog, self._status_colors, self._status_labels),
            catalog_unavailable=unavailable,
            parent=self,
        )
        if dialog.exec() != SourceStatusColorsDialog.DialogCode.Accepted:
            return
        self._status_colors, self._status_labels = dialog.collect()

    def _current_auth_method(self) -> str:
        method = self.auth_combo.currentData()
        return str(method) if method else AUTH_PASSWORD

    def _on_auth_method_changed(self, *_args) -> None:
        method = self._current_auth_method()
        is_token = method == AUTH_TOKEN
        for widget in (self.login_edit, self.password_edit):
            widget.setVisible(not is_token)
        self.token_edit.setVisible(is_token)

    def _refresh_auth_combo(self, auth_methods: tuple[str, ...]) -> None:
        """Rebuild the method selector from a freshly loaded manifest."""
        methods = auth_methods or (AUTH_PASSWORD,)
        self._auth_methods = methods
        current = self._current_auth_method()
        self.auth_combo.blockSignals(True)
        try:
            self.auth_combo.clear()
            for method in methods:
                self.auth_combo.addItem(AUTH_LABELS.get(method, method), method)
            idx = self.auth_combo.findData(current)
            self.auth_combo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self.auth_combo.blockSignals(False)
        self._on_auth_method_changed()

    def _on_secret_changed(self, _text: str) -> None:
        self._password_dirty = True

    def _resolve_secret_for_check(self) -> str | None:
        """Secret from the form, or saved credentials if the field is empty."""
        method = self._current_auth_method()
        typed = self.token_edit.text() if method == AUTH_TOKEN else self.password_edit.text()
        if typed:
            return typed
        module_id = (self._module_id or "").strip()
        if not module_id or self._host is None:
            return None
        try:
            existing = self._host.get_credentials(module_id)
        except SourceModuleError:
            return None
        if existing is None:
            return None
        if method == AUTH_PASSWORD:
            login = self.login_edit.text().strip()
            if existing[0] != login:
                return None
        return existing[1]

    def _check_login(self) -> None:
        if self._host is None:
            QMessageBox.warning(self, "Модуль", "Host модулей недоступен")
            return
        module_id = (self._module_id or "").strip()
        if not module_id:
            QMessageBox.warning(
                self, "Модуль", "Сначала установите модуль (скачайте zip)"
            )
            return
        method = self._current_auth_method()
        secret = self._resolve_secret_for_check()
        login = "" if method == AUTH_TOKEN else self.login_edit.text().strip()
        if method == AUTH_PASSWORD and not login:
            QMessageBox.warning(self, "Модуль", "Укажите логин")
            return
        if not secret:
            QMessageBox.warning(
                self, "Модуль", "Укажите пароль" if method == AUTH_PASSWORD else "Укажите токен"
            )
            return
        self.auth_status.setText("Проверка…")
        self.auth_status.setStyleSheet("color: #64748b;")
        try:
            self._host.check_login(module_id, login, secret, auth_method=method)
        except SourceModuleError as exc:
            logger.warning("Auth check failed module=%s: %s", module_id, exc)
            self.auth_status.setText(str(exc))
            self.auth_status.setStyleSheet("color: #b91c1c;")
            QMessageBox.warning(self, "Вход", str(exc))
            return
        self.auth_status.setText("OK")
        self.auth_status.setStyleSheet("color: #15803d;")
        QMessageBox.information(self, "Вход", "OK")

    def to_config(self) -> SourceModuleConfig:
        version_text = self.version_label.text()
        return SourceModuleConfig(
            github_repo=self.github_edit.text().strip(),
            enabled=self.enabled_cb.isChecked(),
            module_id=self._module_id or "",
            display_name=self._display_name
            or (self.title() if self.title() != "Модуль источника" else ""),
            installed_version=version_text if version_text != "не установлен" else "",
            login=self.login_edit.text().strip(),
            auth_method=self._current_auth_method(),
            update_asset_name=self._update_asset_name,
            update_asset_pattern=self._update_asset_pattern,
        )

    def save_credentials_if_needed(self, host: SourceHost) -> None:
        module_id = self._module_id.strip() if self._module_id else ""
        method = self._current_auth_method()
        if not module_id:
            return
        if method == AUTH_TOKEN:
            secret_field = self.token_edit
            login = ""
        else:
            secret_field = self.password_edit
            login = self.login_edit.text().strip()
        if method == AUTH_PASSWORD and not login:
            return
        if not self._password_dirty and not secret_field.text():
            existing = None
            try:
                existing = host.get_credentials(module_id)
            except SourceModuleError:
                existing = None
            if existing is None:
                return
            if method == AUTH_PASSWORD and existing[0] != login:
                host.set_credentials(module_id, login, existing[1], auth_method=method)
            return
        secret = secret_field.text()
        if not secret:
            return
        host.set_credentials(module_id, login, secret, auth_method=method)
        self._password_dirty = False
        secret_field.clear()

    def _check_release(self) -> None:
        url = self.github_edit.text().strip()
        logger.debug("UI: check module release url=%s", url)
        try:
            release = fetch_latest_module_release(url)
        except SourceModuleError as exc:
            QMessageBox.warning(self, "Модуль", str(exc))
            return
        logger.debug("UI: module release tag=%s", release.tag)
        QMessageBox.information(
            self,
            "Релиз модуля",
            f"Последний релиз: {release.tag}\n"
            f"Архивов zip: {sum(1 for a in release.assets if a.name.endswith('.zip'))}",
        )

    def _install(self) -> None:
        if self._host is None:
            QMessageBox.warning(self, "Модуль", "Host модулей недоступен")
            return
        url = self.github_edit.text().strip()
        logger.debug("UI: install module zip url=%s", url)
        try:
            manifest = self._host.install_from_github(
                url,
                module_id=self._module_id or None,
                enabled=self.enabled_cb.isChecked(),
            )
        except SourceModuleError as exc:
            logger.warning("Module install failed: %s", exc)
            QMessageBox.warning(self, "Модуль", str(exc))
            return
        logger.debug(
            "UI: module installed id=%s version=%s",
            manifest.id,
            manifest.version,
        )
        self._module_id = manifest.id
        self._display_name = manifest.display_name
        self._update_asset_name = manifest.update.asset_name
        self._update_asset_pattern = manifest.update.asset_pattern
        self._load_highlight(manifest.id)
        self.id_label.setText(manifest.id)
        self.version_label.setText(manifest.version)
        self.setTitle(manifest.display_name)
        self._refresh_auth_combo(manifest.auth_methods)
        QMessageBox.information(
            self,
            "Модуль",
            f"Установлен «{manifest.display_name}» {manifest.version}",
        )

    def _delete(self) -> None:
        module_id = (self._module_id or "").strip()
        if self._host is None:
            self.deleted.emit(self)
            return
        if not module_id:
            self.deleted.emit(self)
            return
        linked = self._host.repo.count_tasks_for_source_module(module_id)
        msg = (
            f"Удалить модуль «{module_id}»?\n"
            f"Будут удалены zip, запись реестра и учётные данные."
        )
        if linked:
            msg += (
                f"\n\nУ {linked} заявок будет очищена привязка к источнику "
                "(source_module_id / external_id / source_label)."
            )
        reply = QMessageBox.question(
            self,
            "Удалить модуль",
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            cleared = self._host.uninstall_module(module_id)
        except SourceModuleError as exc:
            QMessageBox.warning(self, "Модуль", str(exc))
            return
        if cleared:
            QMessageBox.information(
                self,
                "Модуль",
                f"Модуль удалён. Очищена привязка у {cleared} заявок.",
            )
        self.deleted.emit(self)
