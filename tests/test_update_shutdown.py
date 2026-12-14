"""The update QThread must outlive QThread::finish.

Destroying it from a posted deleteLater while finish() is still tearing
down the worker is the SEGV in QObject::removeConnection / QThread::~QThread.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("shiboken6")


def test_update_thread_stays_alive_until_finish_returns(tmp_path: Path, qtbot, monkeypatch):
    import shiboken6
    from PySide6.QtCore import QObject, QThread, Qt

    from taskmanager.infrastructure.sqlite_repo import SqliteRepository
    from taskmanager.services.settings_service import Settings, SettingsStore
    from taskmanager.services.task_service import TaskService
    from taskmanager.ui.main_window import MainWindow
    from taskmanager.ui.update_worker import UpdateCheckWorker

    def run(self) -> None:
        self.failed.emit("stop")

    monkeypatch.setattr(UpdateCheckWorker, "run", run)

    seen: dict[str, bool] = {}

    class Stall(QObject):
        def stall(self) -> None:
            time.sleep(0.05)
            seen["valid"] = shiboken6.isValid(self._thread)

    real_start = QThread.start

    def start_and_stall(self, *args, **kwargs):
        stall = Stall()
        stall._thread = self
        stall.moveToThread(self)
        self.finished.connect(stall.stall, Qt.ConnectionType.DirectConnection)
        self._stall = stall
        return real_start(self, *args, **kwargs)

    monkeypatch.setattr(QThread, "start", start_and_stall)

    work = tmp_path / "work"
    work.mkdir()
    store = SettingsStore(tmp_path / "settings.json")
    settings = Settings(work_dir=str(work))
    store.save(settings)
    repo = SqliteRepository(tmp_path / "shutdown.db")
    service = TaskService(repo, settings)
    window = MainWindow(service, settings, store)
    qtbot.addWidget(window, before_close_func=lambda w: setattr(w, "_close_without_quit", True))
    window.show()
    window.start_update_check(quiet=True)
    qtbot.waitUntil(lambda: "valid" in seen, timeout=3000)
    assert seen["valid"] is True
    repo.close()
