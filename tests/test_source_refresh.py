"""Refresh from source keeps Comment; overwrites description/priority/links."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from taskmanager.infrastructure.sqlite_repo import SqliteRepository
from taskmanager.services.settings_service import Settings, SourceModuleConfig
from taskmanager.services.source_host import SourceHost
from taskmanager.services.source_protocol import (
    SourceDraft,
    SourceFileMeta,
    SourceHistoryEntry,
    SourceListPage,
    SourceModuleError,
)
from taskmanager.services.task_service import CreateTaskRequest, TaskService


@dataclass
class _FakeModule:
    id: str = "fake"
    display_name: str = "Fake"
    version: str = "0.0.1"
    api_version: str = "1"
    draft: SourceDraft | None = None

    def configure(self, *, login: str, password: str, auth_method: str = "password") -> None:
        return None

    def list_statuses(self):
        return []

    def list_priorities(self):
        return []

    def list_items(self, page: int = 1, status_filters=None) -> SourceListPage:
        return SourceListPage(items=[], page=page)

    def get_item(self, external_id: str) -> SourceDraft:
        assert self.draft is not None
        return self.draft

    download_calls: int = 0

    def download_files(self, external_id, dest_dir, existing_names=None):
        self.download_calls += 1
        return []


def test_refresh_preserves_comment(tmp_path: Path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    settings = Settings(work_dir=str(work))
    repo = SqliteRepository(tmp_path / "t.db")
    service = TaskService(repo, settings)
    repo.upsert_source_module(
        module_id="fake", enabled=True, display_name="Fake"
    )
    host = SourceHost(repo, settings, service, modules_base=tmp_path)
    fake = _FakeModule(
        draft=SourceDraft(
            external_id="9",
            number="9",
            description="from source",
            priority=0,
            links=[("Razr", "https://example/9")],
            files=[],
            source_label="Fake",
            source_status_id="3",
            source_status_label="В работе",
        )
    )
    host._by_id["fake"] = type(
        "L",
        (),
        {
            "config": SourceModuleConfig(module_id="fake", enabled=True, display_name="Fake"),
            "manifest": None,
            "module": fake,
            "load_error": None,
        },
    )()
    # Bypass credentials
    monkeypatch.setattr(host, "get_credentials", lambda mid: ("u", "p"))

    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,  # type: ignore[arg-type]
            number="9",
            description="old",
            comment="<b>keep me</b>",
            priority=10,
            create_folder=False,
            source_module_id="fake",
            external_id="9",
            source_label="Fake",
            source_status_id="10",
            source_status_label="Старое",
            links=[("Razr", "https://old"), ("Заметки", "/tmp/n")],
        )
    )
    refreshed = host.refresh_task_from_source(task.id)  # type: ignore[arg-type]
    assert refreshed.comment == "<b>keep me</b>"
    assert "from source" in refreshed.description
    assert refreshed.priority == 0
    assert refreshed.source_status_id == "3"
    assert refreshed.source_status_label == "В работе"
    assert refreshed.display_status == "В работе"
    names = {lnk.name: lnk.target for lnk in refreshed.links}
    assert names["Razr"] == "https://example/9"
    assert names["Заметки"] == "/tmp/n"
    repo.close()


def test_refresh_keeps_priority_when_flag_set(tmp_path: Path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    settings = Settings(work_dir=str(work), keep_priority_on_source_refresh=True)
    repo = SqliteRepository(tmp_path / "t.db")
    service = TaskService(repo, settings)
    repo.upsert_source_module(
        module_id="fake", enabled=True, display_name="Fake"
    )
    host = SourceHost(repo, settings, service, modules_base=tmp_path)
    fake = _FakeModule(
        draft=SourceDraft(
            external_id="9",
            number="9",
            description="from source",
            priority=0,
            links=[("Razr", "https://example/9")],
            files=[],
            source_label="Fake",
            source_status_id="3",
            source_status_label="В работе",
        )
    )
    host._by_id["fake"] = type(
        "L",
        (),
        {
            "config": SourceModuleConfig(module_id="fake", enabled=True, display_name="Fake"),
            "manifest": None,
            "module": fake,
            "load_error": None,
        },
    )()
    monkeypatch.setattr(host, "get_credentials", lambda mid: ("u", "p"))

    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,  # type: ignore[arg-type]
            number="9",
            description="old",
            comment="<b>keep me</b>",
            priority=10,
            create_folder=False,
            source_module_id="fake",
            external_id="9",
            source_label="Fake",
            source_status_id="10",
            source_status_label="Старое",
            links=[("Razr", "https://old"), ("Заметки", "/tmp/n")],
        )
    )
    refreshed = host.refresh_task_from_source(task.id)  # type: ignore[arg-type]
    assert refreshed.priority == 10
    assert refreshed.comment == "<b>keep me</b>"
    assert "from source" in refreshed.description
    assert refreshed.source_status_id == "3"
    assert refreshed.source_status_label == "В работе"
    names = {lnk.name: lnk.target for lnk in refreshed.links}
    assert names["Razr"] == "https://example/9"
    assert names["Заметки"] == "/tmp/n"
    repo.close()


def test_refresh_does_not_download_source_files(tmp_path: Path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    settings = Settings(work_dir=str(work))
    repo = SqliteRepository(tmp_path / "t.db")
    service = TaskService(repo, settings)
    repo.upsert_source_module(
        module_id="fake", enabled=True, display_name="Fake"
    )
    host = SourceHost(repo, settings, service, modules_base=tmp_path)
    fake = _FakeModule(
        draft=SourceDraft(
            external_id="9",
            number="9",
            description="from source",
            priority=0,
            files=[SourceFileMeta("1", "doc.pdf")],
            source_label="Fake",
        )
    )
    host._by_id["fake"] = type(
        "L",
        (),
        {
            "config": SourceModuleConfig(module_id="fake", enabled=True, display_name="Fake"),
            "manifest": None,
            "module": fake,
            "load_error": None,
        },
    )()
    monkeypatch.setattr(host, "get_credentials", lambda mid: ("u", "p"))

    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,  # type: ignore[arg-type]
            number="9",
            description="old",
            create_folder=True,
            source_module_id="fake",
            external_id="9",
            source_label="Fake",
        )
    )
    host.refresh_task_from_source(task.id)  # type: ignore[arg-type]
    assert fake.download_calls == 0
    folder = service.task_folder_path(task.id)  # type: ignore[arg-type]
    assert not (folder / "files").exists()
    repo.close()


@dataclass
class _HistoryImageModule(_FakeModule):
    image_calls: list[tuple] = field(default_factory=list)
    writes_file: bool = True

    def download_history_images(self, external_id, dest_dir, existing_names=None):
        self.image_calls.append((external_id, dest_dir, list(existing_names or [])))
        if not self.writes_file:
            return []
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "shot.png").write_bytes(b"PNG")
        return ["shot.png"]


def _host_with(tmp_path: Path, fake, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    settings = Settings(work_dir=str(work))
    repo = SqliteRepository(tmp_path / "t.db")
    service = TaskService(repo, settings)
    repo.upsert_source_module(module_id="fake", enabled=True, display_name="Fake")
    host = SourceHost(repo, settings, service, modules_base=tmp_path)
    host._by_id["fake"] = type(
        "L",
        (),
        {
            "config": SourceModuleConfig(
                module_id="fake", enabled=True, display_name="Fake"
            ),
            "manifest": None,
            "module": fake,
            "load_error": None,
        },
    )()
    monkeypatch.setattr(host, "get_credentials", lambda mid: ("u", "p"))
    return host, service, repo


def test_refresh_saves_history_images_without_other_files(tmp_path: Path, monkeypatch):
    fake = _HistoryImageModule(
        draft=SourceDraft(
            external_id="9",
            number="9",
            description="from source",
            priority=0,
            files=[SourceFileMeta("1", "doc.pdf")],
            history=[
                SourceHistoryEntry(
                    date="1",
                    user_name="А",
                    comment="![shot.png](shot.png)",
                )
            ],
            source_label="Fake",
        )
    )
    host, service, repo = _host_with(tmp_path, fake, monkeypatch)
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,  # type: ignore[arg-type]
            number="9",
            description="old",
            create_folder=True,
            source_module_id="fake",
            external_id="9",
            source_label="Fake",
        )
    )
    seen: list[str] = []

    def run_network(fn):
        seen.append("net")
        return fn()

    refreshed = host.refresh_task_from_source(
        task.id, run_network=run_network  # type: ignore[arg-type]
    )
    folder = service.task_folder_path(refreshed.id)  # type: ignore[arg-type]
    assert (folder / "files" / "shot.png").read_bytes() == b"PNG"
    assert not (folder / "files" / "doc.pdf").exists()
    assert fake.download_calls == 0
    assert seen == ["net", "net"]
    assert repo.list_history(task.id)[0]["comment"] == "![shot.png](shot.png)"
    repo.close()


def test_import_saves_history_images_without_the_files_checkbox(
    tmp_path: Path, monkeypatch
):
    fake = _HistoryImageModule(
        draft=SourceDraft(
            external_id="9",
            number="9",
            description="from source",
            priority=0,
            history=[
                SourceHistoryEntry(date="1", user_name="А", comment="картинка")
            ],
            source_label="Fake",
        )
    )
    host, service, repo = _host_with(tmp_path, fake, monkeypatch)
    project = service.create_project("P")
    task = host.create_task_from_draft(
        project_id=project.id,  # type: ignore[arg-type]
        module_id="fake",
        draft=fake.draft,  # type: ignore[arg-type]
        create_folder=True,
        download_files=False,
    )
    folder = service.task_folder_path(task.id)  # type: ignore[arg-type]
    assert (folder / "files" / "shot.png").read_bytes() == b"PNG"
    assert fake.download_calls == 0
    repo.close()


def test_refresh_without_a_folder_creates_one_when_history_saves_a_file(
    tmp_path: Path, monkeypatch
):
    fake = _HistoryImageModule(
        draft=SourceDraft(
            external_id="9",
            number="9",
            description="from source",
            priority=0,
            history=[
                SourceHistoryEntry(
                    date="1",
                    user_name="А",
                    comment="![shot.png](shot.png)",
                )
            ],
            source_label="Fake",
        )
    )
    host, service, repo = _host_with(tmp_path, fake, monkeypatch)
    project = service.create_project("P")
    template = service.project_folder_path(project.id) / ".template"  # type: ignore[arg-type]
    template.mkdir()
    (template / "marker.txt").write_text("tpl", encoding="utf-8")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,  # type: ignore[arg-type]
            number="9",
            description="old",
            create_folder=False,
            source_module_id="fake",
            external_id="9",
            source_label="Fake",
        )
    )
    host.refresh_task_from_source(task.id)  # type: ignore[arg-type]
    refreshed = service.get_task(task.id)  # type: ignore[arg-type]
    assert refreshed.has_folder
    folder = service.task_folder_path(refreshed.id)  # type: ignore[arg-type]
    assert (folder / "files" / "shot.png").read_bytes() == b"PNG"
    assert not (folder / "marker.txt").exists()
    assert fake.download_calls == 0
    repo.close()


def test_import_without_a_folder_creates_one_when_history_saves_a_file(
    tmp_path: Path, monkeypatch
):
    fake = _HistoryImageModule(
        draft=SourceDraft(
            external_id="9",
            number="9",
            description="from source",
            priority=0,
            history=[
                SourceHistoryEntry(date="1", user_name="А", comment="картинка")
            ],
            source_label="Fake",
        )
    )
    host, service, repo = _host_with(tmp_path, fake, monkeypatch)
    project = service.create_project("P")
    task = host.create_task_from_draft(
        project_id=project.id,  # type: ignore[arg-type]
        module_id="fake",
        draft=fake.draft,  # type: ignore[arg-type]
        create_folder=False,
        download_files=False,
    )
    assert task.has_folder
    folder = service.task_folder_path(task.id)  # type: ignore[arg-type]
    assert (folder / "files" / "shot.png").read_bytes() == b"PNG"
    assert fake.download_calls == 0
    repo.close()


def test_refresh_without_a_folder_and_without_files_does_not_create_one(
    tmp_path: Path, monkeypatch
):
    fake = _HistoryImageModule(
        writes_file=False,
        draft=SourceDraft(
            external_id="9",
            number="9",
            description="from source",
            priority=0,
            history=[
                SourceHistoryEntry(date="1", user_name="А", comment="только текст")
            ],
            source_label="Fake",
        ),
    )
    host, service, repo = _host_with(tmp_path, fake, monkeypatch)
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,  # type: ignore[arg-type]
            number="9",
            description="old",
            create_folder=False,
            source_module_id="fake",
            external_id="9",
            source_label="Fake",
        )
    )
    host.refresh_task_from_source(task.id)  # type: ignore[arg-type]
    refreshed = service.get_task(task.id)  # type: ignore[arg-type]
    assert fake.image_calls
    assert not refreshed.has_folder
    assert repo.list_history(task.id)[0]["comment"] == "только текст"
    repo.close()


def test_refresh_keeps_the_task_when_history_images_are_cancelled(
    tmp_path: Path, monkeypatch
):
    class CancelModule(_HistoryImageModule):
        def download_history_images(self, external_id, dest_dir, existing_names=None):
            raise SourceModuleError("Запрос отменён", cause=_Cancelled())

    fake = CancelModule(
        draft=SourceDraft(
            external_id="9",
            number="9",
            description="from source",
            priority=0,
            history=[SourceHistoryEntry(date="1", user_name="А", comment="текст")],
            source_label="Fake",
        )
    )
    host, service, repo = _host_with(tmp_path, fake, monkeypatch)
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,  # type: ignore[arg-type]
            number="9",
            description="old",
            create_folder=True,
            source_module_id="fake",
            external_id="9",
            source_label="Fake",
        )
    )
    refreshed = host.refresh_task_from_source(task.id)  # type: ignore[arg-type]
    assert refreshed.description == "from source"
    assert repo.list_history(task.id)[0]["comment"] == "текст"
    repo.close()


class _Cancelled(Exception):
    cancelled = True
