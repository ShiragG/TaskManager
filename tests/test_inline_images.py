"""Inline images in Description/Comment: host extract, import/refresh, save."""

from __future__ import annotations

import hashlib
from pathlib import Path

from taskmanager.infrastructure.sqlite_repo import SqliteRepository
from taskmanager.services.inline_images import (
    IMAGES_DIR_NAME,
    apply_inline_images,
    apply_inline_images_for_task,
)
from taskmanager.services.settings_service import Settings, SourceModuleConfig
from taskmanager.services.source_host import SourceHost
from taskmanager.services.source_protocol import SourceDraft, SourceFileMeta
from taskmanager.services.task_service import CreateTaskRequest, TaskService, UpdateTaskRequest

# Valid 1x1 RGB PNG
PNG_1x1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c63f8cfc0000003010100c9fe92ef0000000049454e44ae426082"
)
PNG_HEX = PNG_1x1.hex()
PNG_SHA256 = "b1ff9c8ea3a780bad09b346c423d2d0e46815926879b18e841d928376a946640"
assert hashlib.sha256(PNG_1x1).hexdigest() == PNG_SHA256

# Tiny JPEG (magic FFD8FF); payload only needs to sniff as JPEG
JPEG_BYTES = bytes.fromhex(
    "ffd8ffe000104a46494600010100000100010000ffdb0043000806060706050807070709"
    "09080a0c140d0c0b0b0c1912130f141d1a1f1e1d1a1c1c20242e2720222c231c1c283729"
    "2c30313434341f27393d38323c2e333432ffc0000b080001000101011100ffc400141001"
    "00000000000000000000000000000000ffda0008000100110000003f00fbffd9"
)
JPEG_HEX = JPEG_BYTES.hex()
JPEG_SHA256 = hashlib.sha256(JPEG_BYTES).hexdigest()


def _images_dir(folder: Path) -> Path:
    return folder / IMAGES_DIR_NAME


def _image_file(folder: Path, name: str) -> Path:
    return _images_dir(folder) / name


def _host(tmp_path: Path) -> tuple[SourceHost, TaskService, SqliteRepository]:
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
            "module": None,
            "load_error": None,
        },
    )()
    return host, service, repo


def _draft(*, description: str, files: list[SourceFileMeta] | None = None) -> SourceDraft:
    return SourceDraft(
        external_id="42",
        number="42",
        description=description,
        priority=5,
        links=[],
        files=list(files) if files is not None else [SourceFileMeta("att", "doc.pdf")],
        source_label="Fake",
        source_status_id="1",
        source_status_label="Open",
    )


def test_import_hex_png_writes_hash_file_and_img(tmp_path: Path):
    host, service, repo = _host(tmp_path)
    project = service.create_project("P")
    files = [SourceFileMeta("att", "doc.pdf")]
    draft = _draft(description=f"see\n{PNG_HEX}", files=files)
    task = host.create_task_from_draft(
        project_id=project.id,  # type: ignore[arg-type]
        module_id="fake",
        draft=draft,
        create_folder=True,
        download_files=False,
    )
    folder = service.task_folder_path(task.id)  # type: ignore[arg-type]
    stored = _image_file(folder, f"{PNG_SHA256}.png")
    assert stored.is_file()
    assert stored.read_bytes() == PNG_1x1
    assert not (folder / f"{PNG_SHA256}.png").exists()
    assert f"![](.images/{PNG_SHA256}.png)" in task.description
    assert "<img" not in task.description
    assert "file://" not in task.description
    assert PNG_HEX not in task.description.replace(" ", "")
    assert draft.files == files
    assert (folder / "doc.pdf").exists() is False
    repo.close()


def test_import_base64_png_writes_hash_file(tmp_path: Path):
    import base64

    host, service, repo = _host(tmp_path)
    project = service.create_project("P")
    dump = base64.b64encode(PNG_1x1).decode("ascii")
    task = host.create_task_from_draft(
        project_id=project.id,  # type: ignore[arg-type]
        module_id="fake",
        draft=_draft(description=dump),
        create_folder=True,
    )
    folder = service.task_folder_path(task.id)  # type: ignore[arg-type]
    assert _image_file(folder, f"{PNG_SHA256}.png").read_bytes() == PNG_1x1
    assert f"![](.images/{PNG_SHA256}.png)" in task.description
    repo.close()


def test_import_hex_jpeg_writes_hash_file(tmp_path: Path):
    host, service, repo = _host(tmp_path)
    project = service.create_project("P")
    task = host.create_task_from_draft(
        project_id=project.id,  # type: ignore[arg-type]
        module_id="fake",
        draft=_draft(description=JPEG_HEX),
        create_folder=True,
    )
    folder = service.task_folder_path(task.id)  # type: ignore[arg-type]
    stored = _image_file(folder, f"{JPEG_SHA256}.jpeg")
    assert stored.is_file()
    assert stored.read_bytes() == JPEG_BYTES
    assert f"![](.images/{JPEG_SHA256}.jpeg)" in task.description
    repo.close()


def test_refresh_same_picture_reuses_hash_filename(tmp_path: Path, monkeypatch):
    host, service, repo = _host(tmp_path)
    project = service.create_project("P")
    draft = _draft(description=f"v1\n{PNG_HEX}")
    task = host.create_task_from_draft(
        project_id=project.id,  # type: ignore[arg-type]
        module_id="fake",
        draft=draft,
        create_folder=True,
    )
    folder = service.task_folder_path(task.id)  # type: ignore[arg-type]
    first = list(_images_dir(folder).glob(f"{PNG_SHA256}.*"))
    assert len(first) == 1

    class _Mod:
        def configure(self, *, login, password, auth_method="password"):
            return None

        def get_item(self, external_id):
            return _draft(description=f"v2\n{PNG_HEX}")

        def list_statuses(self):
            return []

        def list_priorities(self):
            return []

        def list_items(self, page=1, status_filters=None):
            raise AssertionError("unused")

        def download_files(self, *a, **k):
            raise AssertionError("must not touch SourceDraft.files / download")

    host._by_id["fake"].module = _Mod()
    monkeypatch.setattr(host, "get_credentials", lambda mid: ("u", "p"))
    refreshed = host.refresh_task_from_source(task.id)  # type: ignore[arg-type]
    pngs = list(_images_dir(folder).glob(f"{PNG_SHA256}.*"))
    assert len(pngs) == 1
    assert pngs[0].name == first[0].name
    assert "v2" in refreshed.description
    assert f"![](.images/{PNG_SHA256}.png)" in refreshed.description
    repo.close()


def test_import_without_folder_creates_folder_for_image(tmp_path: Path):
    host, service, repo = _host(tmp_path)
    project = service.create_project("P")
    task = host.create_task_from_draft(
        project_id=project.id,  # type: ignore[arg-type]
        module_id="fake",
        draft=_draft(description=PNG_HEX),
        create_folder=False,
    )
    reloaded = service.get_task(task.id)  # type: ignore[arg-type]
    assert reloaded.has_folder is True
    folder = service.task_folder_path(reloaded.id)  # type: ignore[arg-type]
    assert _image_file(folder, f"{PNG_SHA256}.png").is_file()
    repo.close()


def test_refresh_does_not_delete_orphan_hash_files(tmp_path: Path, monkeypatch):
    host, service, repo = _host(tmp_path)
    project = service.create_project("P")
    task = host.create_task_from_draft(
        project_id=project.id,  # type: ignore[arg-type]
        module_id="fake",
        draft=_draft(description=PNG_HEX),
        create_folder=True,
    )
    folder = service.task_folder_path(task.id)  # type: ignore[arg-type]
    orphan = folder / ("0" * 64 + ".png")
    orphan.write_bytes(b"leftover")

    class _Mod:
        def configure(self, *, login, password, auth_method="password"):
            return None

        def get_item(self, external_id):
            return _draft(description=PNG_HEX)

        def list_statuses(self):
            return []

        def list_priorities(self):
            return []

        def list_items(self, page=1, status_filters=None):
            raise AssertionError("unused")

        def download_files(self, *a, **k):
            return []

    host._by_id["fake"].module = _Mod()
    monkeypatch.setattr(host, "get_credentials", lambda mid: ("u", "p"))
    host.refresh_task_from_source(task.id)  # type: ignore[arg-type]
    assert orphan.is_file()
    assert orphan.read_bytes() == b"leftover"
    repo.close()


def test_existing_hex_in_sqlite_unchanged_until_refresh(tmp_path: Path, monkeypatch):
    host, service, repo = _host(tmp_path)
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,  # type: ignore[arg-type]
            number="7",
            description=PNG_HEX,
            create_folder=True,
            source_module_id="fake",
            external_id="42",
            source_label="Fake",
        )
    )
    loaded = service.get_task(task.id)  # type: ignore[arg-type]
    assert PNG_HEX in loaded.description
    assert "<img" not in loaded.description
    folder = service.task_folder_path(task.id)  # type: ignore[arg-type]
    assert not list(folder.glob("*.png"))

    class _Mod:
        def configure(self, *, login, password, auth_method="password"):
            return None

        def get_item(self, external_id):
            return _draft(description=PNG_HEX)

        def list_statuses(self):
            return []

        def list_priorities(self):
            return []

        def list_items(self, page=1, status_filters=None):
            raise AssertionError("unused")

        def download_files(self, *a, **k):
            return []

    host._by_id["fake"].module = _Mod()
    monkeypatch.setattr(host, "get_credentials", lambda mid: ("u", "p"))
    refreshed = host.refresh_task_from_source(task.id)  # type: ignore[arg-type]
    assert f"![](.images/{PNG_SHA256}.png)" in refreshed.description
    assert _image_file(folder, f"{PNG_SHA256}.png").is_file()
    repo.close()


def test_save_description_hex_dump_substitutes(tmp_path: Path):
    _, service, repo = _host(tmp_path)
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,  # type: ignore[arg-type]
            number="1",
            description="old",
            create_folder=True,
        )
    )
    html = f"note<br>\n{PNG_HEX}"
    new_html = apply_inline_images_for_task(service, task.id, html)  # type: ignore[arg-type]
    service.update_task(task.id, UpdateTaskRequest(description=new_html))  # type: ignore[arg-type]
    got = service.get_task(task.id)  # type: ignore[arg-type]
    folder = service.task_folder_path(task.id)  # type: ignore[arg-type]
    assert "<img" in got.description
    assert _image_file(folder, f"{PNG_SHA256}.png").read_bytes() == PNG_1x1
    assert not (folder / f"{PNG_SHA256}.png").exists()
    repo.close()


def test_save_comment_hex_dump_substitutes(tmp_path: Path):
    _, service, repo = _host(tmp_path)
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,  # type: ignore[arg-type]
            number="1",
            comment="old",
            create_folder=True,
        )
    )
    html = PNG_HEX
    new_html = apply_inline_images_for_task(service, task.id, html)  # type: ignore[arg-type]
    service.update_task(task.id, UpdateTaskRequest(comment=new_html))  # type: ignore[arg-type]
    got = service.get_task(task.id)  # type: ignore[arg-type]
    folder = service.task_folder_path(task.id)  # type: ignore[arg-type]
    assert "<img" in got.comment
    assert _image_file(folder, f"{PNG_SHA256}.png").is_file()
    repo.close()


def test_save_without_folder_creates_folder(tmp_path: Path):
    _, service, repo = _host(tmp_path)
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,  # type: ignore[arg-type]
            number="1",
            description="old",
            create_folder=False,
        )
    )
    assert task.has_folder is False
    html = PNG_HEX
    new_html = apply_inline_images_for_task(service, task.id, html)  # type: ignore[arg-type]
    service.update_task(task.id, UpdateTaskRequest(description=new_html))  # type: ignore[arg-type]
    got = service.get_task(task.id)  # type: ignore[arg-type]
    assert got.has_folder is True
    folder = service.task_folder_path(got.id)  # type: ignore[arg-type]
    assert _image_file(folder, f"{PNG_SHA256}.png").is_file()
    repo.close()


def test_data_uri_on_save_becomes_hash_file(tmp_path: Path):
    dest = tmp_path / "folder"
    dest.mkdir()
    import base64

    uri = "data:image/png;base64," + base64.b64encode(PNG_1x1).decode("ascii")
    html = f'<p>x</p><img src="{uri}">'
    new_html, names = apply_inline_images(html, dest)
    assert names == [f"{PNG_SHA256}.png"]
    assert (dest / names[0]).read_bytes() == PNG_1x1
    assert uri not in new_html
    assert "<img" in new_html
    assert "<a href=" in new_html
    assert "file://" in new_html


def test_save_task_html_extracts_description_and_comment(tmp_path: Path, qtbot):
    from taskmanager.services.settings_service import SettingsStore
    from taskmanager.ui.main_window import MainWindow

    work = tmp_path / "work"
    work.mkdir()
    store = SettingsStore(tmp_path / "settings.json")
    settings = Settings(work_dir=str(work))
    store.save(settings)
    repo = SqliteRepository(tmp_path / "ui.db")
    service = TaskService(repo, settings)
    window = MainWindow(service, settings, store)
    qtbot.addWidget(window)
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,  # type: ignore[arg-type]
            number="1",
            description="old",
            comment="oldc",
            create_folder=True,
        )
    )
    window._save_task_html(
        task.id,  # type: ignore[arg-type]
        description=f"d\n{PNG_HEX}",
    )
    got = service.get_task(task.id)  # type: ignore[arg-type]
    link = f"![](.images/{PNG_SHA256}.png)"
    assert link in got.description
    assert "<img" not in got.description
    window._save_task_html(
        task.id,  # type: ignore[arg-type]
        comment=PNG_HEX,
    )
    got = service.get_task(task.id)  # type: ignore[arg-type]
    assert link in got.comment
    assert "<img" not in got.comment
    folder = service.task_folder_path(task.id)  # type: ignore[arg-type]
    assert _image_file(folder, f"{PNG_SHA256}.png").is_file()
    repo.close()


def test_existing_root_hash_file_left_in_place(tmp_path: Path):
    dest = tmp_path / "folder"
    dest.mkdir()
    old = dest / f"{PNG_SHA256}.png"
    old.write_bytes(PNG_1x1)
    uri = old.resolve().as_uri()
    html = f'<p>see</p><a href="{uri}"><img src="{uri}"></a>'
    new_html, names = apply_inline_images(html, dest / IMAGES_DIR_NAME)
    assert names == []
    assert old.is_file()
    assert old.read_bytes() == PNG_1x1
    assert not (dest / IMAGES_DIR_NAME / f"{PNG_SHA256}.png").exists()
    assert uri in new_html


def test_editor_insert_image_from_path_uses_data_uri(tmp_path: Path, qtbot):
    from taskmanager.ui.dialogs import RichTextEditDialog

    png_path = tmp_path / "shot.png"
    png_path.write_bytes(PNG_1x1)
    dialog = RichTextEditDialog(title="Описание")
    qtbot.addWidget(dialog)
    assert dialog.insert_image_from_path(str(png_path))
    html = dialog.html
    assert "data:image/png;base64," in html
    assert "<img" in html


def test_editor_rejects_non_image_file(tmp_path: Path, qtbot, monkeypatch):
    from taskmanager.ui.dialogs import RichTextEditDialog

    junk = tmp_path / "x.bin"
    junk.write_bytes(b"not-an-image" * 8)
    dialog = RichTextEditDialog(title="Описание")
    qtbot.addWidget(dialog)
    monkeypatch.setattr(
        "taskmanager.ui.dialogs.QMessageBox.warning", lambda *a, **k: None
    )
    assert dialog.insert_image_from_path(str(junk)) is False
    assert "data:image" not in dialog.html


def test_editor_paste_image_inserts_img(qtbot):
    from PySide6.QtCore import QMimeData, Qt
    from PySide6.QtGui import QColor, QImage
    from taskmanager.ui.dialogs import RichTextEditDialog

    image = QImage(8, 8, QImage.Format.Format_RGB32)
    image.fill(QColor(Qt.GlobalColor.red))
    mime = QMimeData()
    mime.setImageData(image)
    dialog = RichTextEditDialog(title="Комментарий")
    qtbot.addWidget(dialog)
    dialog.editor.insertFromMimeData(mime)
    html = dialog.html
    assert "<img" in html.lower()


def test_editor_open_does_not_extract_existing_hex(qtbot):
    from taskmanager.ui.dialogs import RichTextEditDialog

    dialog = RichTextEditDialog(title="Описание", html=PNG_HEX)
    qtbot.addWidget(dialog)
    assert PNG_HEX in dialog.html
    assert "file://" not in dialog.html


def _img_width(html: str) -> int | None:
    import re

    match = re.search(r"<img\b[^>]*\bwidth\s*=\s*[\"']?(\d+)", html, re.IGNORECASE)
    if match:
        return int(match.group(1))
    match = re.search(r"<img\b[^>]*\bwidth\s*:\s*(\d+)px", html, re.IGNORECASE)
    if match:
        return int(match.group(1))
    return None


def test_editor_insert_image_uses_preview_width(tmp_path: Path, qtbot):
    from taskmanager.ui.dialogs import DEFAULT_IMAGE_PREVIEW_WIDTH, RichTextEditDialog

    png_path = tmp_path / "shot.png"
    png_path.write_bytes(PNG_1x1)
    dialog = RichTextEditDialog(title="Описание")
    qtbot.addWidget(dialog)
    assert dialog.insert_image_from_path(str(png_path))
    width = _img_width(dialog.html)
    assert width is not None
    assert abs(width - DEFAULT_IMAGE_PREVIEW_WIDTH) <= 1


def test_editor_paste_image_uses_data_uri_not_html(qtbot):
    from PySide6.QtCore import QMimeData, Qt
    from PySide6.QtGui import QColor, QImage
    from taskmanager.ui.dialogs import DEFAULT_IMAGE_PREVIEW_WIDTH, RichTextEditDialog

    image = QImage(8, 8, QImage.Format.Format_RGB32)
    image.fill(QColor(Qt.GlobalColor.red))
    mime = QMimeData()
    mime.setImageData(image)
    mime.setHtml("<p>clipboard-html-should-lose</p>")
    dialog = RichTextEditDialog(title="Комментарий")
    qtbot.addWidget(dialog)
    dialog.editor.insertFromMimeData(mime)
    html = dialog.html
    assert "data:image" in html
    assert "clipboard-html-should-lose" not in html
    width = _img_width(html)
    assert width is not None
    assert abs(width - DEFAULT_IMAGE_PREVIEW_WIDTH) <= 1


def test_save_pasted_image_writes_dot_images_and_file_uri(tmp_path: Path, qtbot):
    import base64

    from taskmanager.services.settings_service import SettingsStore
    from taskmanager.ui.main_window import MainWindow

    work = tmp_path / "work"
    work.mkdir()
    store = SettingsStore(tmp_path / "settings.json")
    settings = Settings(work_dir=str(work))
    store.save(settings)
    repo = SqliteRepository(tmp_path / "ui.db")
    service = TaskService(repo, settings)
    window = MainWindow(service, settings, store)
    qtbot.addWidget(window)
    project = service.create_project("P")
    task = service.create_task(
        CreateTaskRequest(
            project_id=project.id,  # type: ignore[arg-type]
            number="1",
            description="old",
            create_folder=True,
        )
    )
    uri = "data:image/png;base64," + base64.b64encode(PNG_1x1).decode("ascii")
    html = f'<p>shot</p><img src="{uri}" width="480">'
    window._save_task_html(task.id, description=html)  # type: ignore[arg-type]
    got = service.get_task(task.id)  # type: ignore[arg-type]
    folder = service.task_folder_path(task.id)  # type: ignore[arg-type]
    stored = _image_file(folder, f"{PNG_SHA256}.png")
    assert stored.is_file()
    assert stored.read_bytes() == PNG_1x1
    assert not (folder / f"{PNG_SHA256}.png").exists()
    assert f"![](.images/{PNG_SHA256}.png)" in got.description
    assert "file://" not in got.description
    assert uri not in got.description
    repo.close()


def test_extractor_keeps_existing_img_width(tmp_path: Path):
    import base64

    dest = tmp_path / "folder"
    dest.mkdir()
    uri = "data:image/png;base64," + base64.b64encode(PNG_1x1).decode("ascii")
    html = f'<p>x</p><img src="{uri}" width="240">'
    new_html, names = apply_inline_images(html, dest)
    assert names == [f"{PNG_SHA256}.png"]
    assert _img_width(new_html) == 240


def _write_rgb_png(path: Path, width: int, height: int) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage

    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor(Qt.GlobalColor.blue))
    assert image.save(str(path), "PNG")


def _document_image_size(editor):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QImage, QPixmap, QTextDocument

    cursors = editor.iter_image_cursors()
    assert cursors
    fmt = cursors[0].charFormat().toImageFormat()
    res = editor.document().resource(
        QTextDocument.ResourceType.ImageResource,
        QUrl(fmt.name()),
    )
    if isinstance(res, QPixmap):
        return res.size()
    if isinstance(res, QImage):
        return res.size()
    raise AssertionError(f"unexpected image resource {type(res)!r}: {res!r}")


def test_editor_setHtml_preview_resource_keeps_original_file(tmp_path: Path, qtbot):
    from taskmanager.ui.dialogs import DEFAULT_IMAGE_PREVIEW_WIDTH, RichTextEditDialog

    png_path = tmp_path / ".images" / "shot.png"
    png_path.parent.mkdir()
    _write_rgb_png(png_path, 1600, 1200)
    original = png_path.read_bytes()
    uri = png_path.resolve().as_uri()
    html = f'<p>shot</p><img src="{uri}" width="{DEFAULT_IMAGE_PREVIEW_WIDTH}">'
    dialog = RichTextEditDialog(title="Описание", html=html)
    qtbot.addWidget(dialog)
    size = _document_image_size(dialog.editor)
    assert size.width() == 1600
    assert size.height() == 1200
    saved = dialog.html
    assert uri in saved or png_path.resolve().as_posix() in saved
    assert "file://" in saved
    assert png_path.read_bytes() == original


def test_editor_paste_large_image_uses_preview_resource(qtbot):
    from PySide6.QtCore import QMimeData, Qt
    from PySide6.QtGui import QColor, QImage
    from taskmanager.ui.dialogs import DEFAULT_IMAGE_PREVIEW_WIDTH, RichTextEditDialog

    image = QImage(1400, 900, QImage.Format.Format_RGB32)
    image.fill(QColor(Qt.GlobalColor.green))
    mime = QMimeData()
    mime.setImageData(image)
    dialog = RichTextEditDialog(title="Комментарий")
    qtbot.addWidget(dialog)
    dialog.editor.insertFromMimeData(mime)
    size = _document_image_size(dialog.editor)
    assert size.width() == 1400
    assert size.height() == 900
    html = dialog.html
    assert "data:image" in html
    width = _img_width(html)
    assert width is not None
    assert abs(width - DEFAULT_IMAGE_PREVIEW_WIDTH) <= 1


def test_editor_dialog_minmax_and_main_window_size(tmp_path: Path, qtbot):
    from PySide6.QtCore import Qt
    from taskmanager.infrastructure.sqlite_repo import SqliteRepository
    from taskmanager.services.settings_service import SettingsStore
    from taskmanager.ui.dialogs import RichTextEditDialog, TaskDialog
    from taskmanager.ui.main_window import MainWindow

    work = tmp_path / "work"
    work.mkdir()
    store = SettingsStore(tmp_path / "settings.json")
    settings = Settings(work_dir=str(work))
    store.save(settings)
    repo = SqliteRepository(tmp_path / "ui.db")
    service = TaskService(repo, settings)
    window = MainWindow(service, settings, store)
    qtbot.addWidget(window)
    window.resize(960, 700)
    task_dialog = TaskDialog(settings, window)
    qtbot.addWidget(task_dialog)
    dialog = RichTextEditDialog(task_dialog, title="Комментарий")
    qtbot.addWidget(dialog)
    flags = dialog.windowFlags()
    assert flags & Qt.WindowType.WindowMinimizeButtonHint
    assert flags & Qt.WindowType.WindowMaximizeButtonHint
    assert abs(dialog.width() - window.width()) <= 40
    assert abs(dialog.height() - window.height()) <= 40
    repo.close()


def test_editor_image_preset_writes_width(tmp_path: Path, qtbot):
    from taskmanager.ui.dialogs import (
        DEFAULT_IMAGE_PREVIEW_WIDTH,
        SMALL_IMAGE_PREVIEW_WIDTH,
        RichTextEditDialog,
    )

    png_path = tmp_path / "shot.png"
    png_path.write_bytes(PNG_1x1)
    dialog = RichTextEditDialog(title="Описание")
    qtbot.addWidget(dialog)
    assert dialog.insert_image_from_path(str(png_path))
    cursors = list(dialog.editor.iter_image_cursors())
    assert cursors
    dialog.editor.set_image_display_width(cursors[0], SMALL_IMAGE_PREVIEW_WIDTH)
    assert _img_width(dialog.html) == SMALL_IMAGE_PREVIEW_WIDTH
    dialog.editor.set_image_display_width(cursors[0], DEFAULT_IMAGE_PREVIEW_WIDTH)
    assert _img_width(dialog.html) == DEFAULT_IMAGE_PREVIEW_WIDTH


def test_editor_insert_uses_settings_preview_width(tmp_path: Path, qtbot):
    from taskmanager.ui.dialogs import SMALL_IMAGE_PREVIEW_WIDTH, RichTextEditDialog

    png_path = tmp_path / "shot.png"
    png_path.write_bytes(PNG_1x1)
    dialog = RichTextEditDialog(
        title="Описание", image_preview_width=SMALL_IMAGE_PREVIEW_WIDTH
    )
    qtbot.addWidget(dialog)
    assert dialog.insert_image_from_path(str(png_path))
    assert _img_width(dialog.html) == SMALL_IMAGE_PREVIEW_WIDTH


def test_editor_open_applies_width_only_when_missing(tmp_path: Path, qtbot):
    from taskmanager.ui.dialogs import (
        DEFAULT_IMAGE_PREVIEW_WIDTH,
        SMALL_IMAGE_PREVIEW_WIDTH,
        RichTextEditDialog,
    )

    png_path = tmp_path / ".images" / "shot.png"
    png_path.parent.mkdir()
    _write_rgb_png(png_path, 800, 600)
    uri = png_path.resolve().as_uri()
    missing = RichTextEditDialog(
        title="Описание",
        html=f'<p>shot</p><img src="{uri}">',
        image_preview_width=SMALL_IMAGE_PREVIEW_WIDTH,
    )
    qtbot.addWidget(missing)
    assert _img_width(missing.html) == SMALL_IMAGE_PREVIEW_WIDTH
    kept = RichTextEditDialog(
        title="Описание",
        html=f'<p>shot</p><img src="{uri}" width="320">',
        image_preview_width=DEFAULT_IMAGE_PREVIEW_WIDTH,
    )
    qtbot.addWidget(kept)
    assert _img_width(kept.html) == 320


def test_editor_original_insert_uses_natural_width(tmp_path: Path, qtbot):
    from taskmanager.services.settings_service import IMAGE_PREVIEW_ORIGINAL
    from taskmanager.ui.dialogs import RichTextEditDialog

    png_path = tmp_path / "shot.png"
    _write_rgb_png(png_path, 640, 480)
    dialog = RichTextEditDialog(
        title="Описание", image_preview_width=IMAGE_PREVIEW_ORIGINAL
    )
    qtbot.addWidget(dialog)
    assert dialog.insert_image_from_path(str(png_path))
    assert _img_width(dialog.html) == 640


def _image_view_center(editor):
    from PySide6.QtCore import QPoint

    viewport = editor.viewport()
    for y in range(0, max(viewport.height(), 1), 4):
        for x in range(0, max(viewport.width(), 1), 4):
            hit = editor._image_hit_at(QPoint(x, y))
            if hit is not None:
                return hit.view_rect.center()
    raise AssertionError("no image in editor viewport")


def _anchor_view_pos(editor):
    from PySide6.QtCore import QPoint

    viewport = editor.viewport()
    for y in range(0, max(viewport.height(), 1), 4):
        for x in range(0, max(viewport.width(), 1), 4):
            pt = QPoint(x, y)
            if editor.anchorAt(pt):
                return pt
    raise AssertionError("no anchor in editor viewport")


def _ctrl_left_click(widget, pos) -> None:
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    local = QPointF(pos)
    event = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        local,
        QPointF(widget.mapToGlobal(pos)),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.ControlModifier,
    )
    widget.mousePressEvent(event)


def test_ctrl_click_image_opens_file_without_ld_library_path(
    tmp_path: Path, qtbot, monkeypatch
):
    import sys

    from taskmanager.ui.dialogs import RichTextEditDialog

    png_path = tmp_path / ".images" / "shot.png"
    png_path.parent.mkdir()
    _write_rgb_png(png_path, 80, 60)
    uri = png_path.resolve().as_uri()
    dialog = RichTextEditDialog(
        title="Описание", html=f'<p>shot</p><img src="{uri}">'
    )
    qtbot.addWidget(dialog)
    dialog.show()

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEIxxxxx/lib")
    launched: list[tuple] = []

    def fake_popen(cmd, *args, **kwargs):
        launched.append((list(cmd), kwargs.get("env")))

        class _Proc:
            pass

        return _Proc()

    monkeypatch.setattr(
        "taskmanager.infrastructure.platform_open.subprocess.Popen",
        fake_popen,
    )

    _ctrl_left_click(dialog.editor, _image_view_center(dialog.editor))

    assert launched
    cmd, env = launched[0]
    assert Path(cmd[1]).resolve() == png_path.resolve()
    assert env is not None
    assert "LD_LIBRARY_PATH" not in env


def test_ctrl_click_without_target_logs_warning(qtbot, caplog):
    import logging

    from PySide6.QtCore import QPoint
    from taskmanager.ui.dialogs import RichTextEditDialog

    dialog = RichTextEditDialog(title="Описание", html="<p>just text</p>")
    qtbot.addWidget(dialog)
    dialog.show()
    caplog.set_level(logging.WARNING, logger="taskmanager.ui.dialogs")
    _ctrl_left_click(dialog.editor, QPoint(12, 12))
    assert "no href or image src" in caplog.text


def test_ctrl_click_missing_file_logs_warning_and_shows_message(
    qtbot, monkeypatch, caplog
):
    import logging

    from taskmanager.ui.dialogs import RichTextEditDialog

    dialog = RichTextEditDialog(
        title="Описание",
        html='<p><a href="file:///no/such/taskmanager/image.png">pic</a></p>',
    )
    qtbot.addWidget(dialog)
    dialog.show()
    shown: list = []
    monkeypatch.setattr(
        "taskmanager.ui.dialogs.QMessageBox.warning",
        lambda *a, **k: shown.append((a, k)),
    )
    caplog.set_level(logging.WARNING, logger="taskmanager.ui.dialogs")
    _ctrl_left_click(dialog.editor, _anchor_view_pos(dialog.editor))
    assert shown
    assert "failed to open" in caplog.text

