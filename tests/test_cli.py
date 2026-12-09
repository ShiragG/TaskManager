from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from taskmanager.main import run
from taskmanager.services.settings_service import Settings, SettingsStore


@pytest.fixture
def isolated_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr("taskmanager.infrastructure.paths.app_dir", lambda: tmp_path)
    SettingsStore(tmp_path / "settings.json").save(
        Settings(
            work_dir=str(work),
            create_task_folder=False,
            check_updates_on_startup=False,
            check_module_updates_on_startup=False,
        )
    )
    return tmp_path


def invoke(*args: str) -> int:
    return run(["taskmanager", *args])


def test_help_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert invoke("--help") == 0
    out = capsys.readouterr().out
    assert "Usage:" in out
    assert "Commands" in out
    assert "Options" in out
    assert "project" in out
    assert "task" in out
    assert "link" in out
    assert "source" in out
    assert "--help-all" in out


def test_help_all_prints_nested_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert invoke("--help-all") == 0
    out = capsys.readouterr().out
    assert out.count("Usage:") >= 4
    assert "project list" in out
    assert "task search" in out
    assert "task source" in out
    assert "source module" in out
    assert "link add" in out
    assert not out.lstrip().startswith("{")


def test_help_all_ignores_json_flag(capsys: pytest.CaptureFixture[str]) -> None:
    assert invoke("--json", "--help-all") == 0
    out = capsys.readouterr().out
    assert "Usage:" in out
    assert "task source" in out
    assert not out.lstrip().startswith("{")


def _src_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "src"


def _cli_subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    src = str(_src_dir())
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = src if not existing else src + os.pathsep + existing
    return env


def _importtime_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-X", "importtime", "-m", "taskmanager", *args],
        capture_output=True,
        text=True,
        env=_cli_subprocess_env(),
        check=False,
    )


def _assert_help_path_skips_qt(result: subprocess.CompletedProcess[str]) -> None:
    imported = result.stderr
    assert "PySide6" not in imported
    assert "taskmanager.cli.commands" not in imported
    assert "taskmanager.services.task_service" not in imported


def test_help_does_not_import_pyside6() -> None:
    result = _importtime_cli("--help")
    assert result.returncode == 0
    assert "Usage:" in result.stdout
    _assert_help_path_skips_qt(result)


def test_help_all_does_not_import_pyside6() -> None:
    result = _importtime_cli("--help-all")
    assert result.returncode == 0
    assert result.stdout.count("Usage:") >= 4
    _assert_help_path_skips_qt(result)


def test_usage_error_does_not_import_pyside6() -> None:
    result = _importtime_cli("nope")
    assert result.returncode == 2
    _assert_help_path_skips_qt(result)


def test_unknown_command_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    assert invoke("nope") == 2
    err = capsys.readouterr().err
    assert "invalid choice" in err.lower() or "unknown" in err.lower()


def test_unknown_command_json_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert invoke("--json", "nope") == 2
    payload = json.loads(capsys.readouterr().err)
    assert payload["code"] == "usage"
    assert payload["error"]


def test_no_arguments_uses_gui_not_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    gui: list[list[str]] = []
    monkeypatch.setattr(
        "taskmanager.main.run_gui",
        lambda argv: gui.append(list(argv)) or 0,
    )

    def boom(_argv: list[str]) -> int:
        raise AssertionError("CLI must not run without extra argv")

    monkeypatch.setattr("taskmanager.cli.run_cli", boom)
    assert run(["taskmanager"]) == 0
    assert gui == [["taskmanager"]]


def test_project_list_create_get_and_comment_append(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert invoke("--human", "project", "create", "--name", "Alpha") == 0
    assert capsys.readouterr().out.strip() == "Alpha"

    assert invoke("--human", "project", "list") == 0
    listed = capsys.readouterr().out
    assert "NAME" in listed
    assert "Alpha" in listed

    assert invoke(
        "--human",
        "task",
        "create",
        "--project",
        "Alpha",
        "--number",
        "42",
        "--description",
        "hello",
    ) == 0
    assert capsys.readouterr().out.strip() == "42"

    assert invoke("--human", "task", "list", "--project", "Alpha") == 0
    table = capsys.readouterr().out
    assert "PRIORITY" in table
    assert "42" in table
    assert "hello" in table

    assert invoke("task", "get", "--project", "Alpha", "--number", "42") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["number"] == "42"
    assert payload["project"] == "Alpha"
    assert payload["description"] == "hello"
    assert "description_plain" not in payload
    assert "comment_plain" not in payload
    assert payload["priority"] == 10
    assert payload["folder"] is None
    assert "id" not in payload
    assert payload["links"] == []

    assert (
        invoke(
            "task",
            "comment",
            "append",
            "--project",
            "Alpha",
            "--number",
            "42",
            "--text",
            "note <ok>",
        )
        == 0
    )
    appended = json.loads(capsys.readouterr().out)
    assert set(appended) == {"project", "number", "comment"}
    assert appended["project"] == "Alpha"
    assert appended["number"] == "42"
    assert "<p>" not in appended["comment"]
    assert "note <ok>" in appended["comment"]
    assert "note &lt;ok&gt;" not in appended["comment"]
    assert re.search(r"^## \d{4}-\d{2}-\d{2} \d{2}:\d{2}$", appended["comment"], re.M)
    assert invoke("task", "get", "--project", "Alpha", "--number", "42") == 0
    after = json.loads(capsys.readouterr().out)
    assert after["comment"] == appended["comment"]


def test_comment_append_reads_stdin(
    isolated_app: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    invoke("project", "create", "--name", "Alpha")
    invoke("task", "create", "--project", "Alpha", "--number", "1", "--comment", "keep")
    capsys.readouterr()
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("from stdin\n- [ ] item"))
    assert (
        invoke(
            "task",
            "comment",
            "append",
            "--project",
            "Alpha",
            "--number",
            "1",
            "--text",
            "-",
        )
        == 0
    )
    capsys.readouterr()
    assert invoke("task", "get", "--project", "Alpha", "--number", "1", "--field", "comment") == 0
    comment = json.loads(capsys.readouterr().out)
    assert comment.startswith("keep\n\n## ")
    assert "- [ ] item" in comment
    assert "<p>" not in comment


def test_folder_null_then_ensure(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert invoke("project", "create", "--name", "Beta") == 0
    capsys.readouterr()
    assert invoke("task", "create", "--project", "Beta", "--number", "1") == 0
    capsys.readouterr()

    assert invoke("task", "get", "--project", "Beta", "--number", "1", "--field", "folder") == 0
    assert capsys.readouterr().out.strip() == "null"

    assert invoke("task", "folder", "--project", "Beta", "--number", "1") == 1
    err = capsys.readouterr().err
    assert "no folder" in err.lower()

    assert invoke("--human", "task", "folder", "ensure", "--project", "Beta", "--number", "1") == 0
    path = Path(capsys.readouterr().out.strip())
    assert path.is_dir()

    assert invoke("task", "get", "--project", "Beta", "--number", "1") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["folder"] == str(path)
    assert payload["has_folder"] is True


def test_cli_runs_while_instance_lock_held(
    isolated_app: Path, qtbot, capsys: pytest.CaptureFixture[str]
) -> None:
    from taskmanager.infrastructure.single_instance import InstanceGuard

    guard = InstanceGuard(isolated_app)
    assert guard.try_become_primary()
    try:
        assert invoke("--human", "project", "list") == 0
        out = capsys.readouterr().out
        assert "NAME" in out
    finally:
        guard.release()


def test_hide_archive_restore_delete(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invoke("project", "create", "--name", "Gamma")
    invoke("task", "create", "--project", "Gamma", "--number", "7")
    capsys.readouterr()

    assert invoke("task", "hide", "--project", "Gamma", "--number", "7") == 0
    capsys.readouterr()
    assert invoke("--human", "task", "list", "--project", "Gamma") == 0
    assert "7" not in _task_numbers(capsys.readouterr().out)
    assert invoke("--human", "task", "list", "--project", "Gamma", "--hidden") == 0
    assert "7" in _task_numbers(capsys.readouterr().out)

    assert invoke("task", "unhide", "--project", "Gamma", "--number", "7") == 0
    assert invoke("task", "archive", "--project", "Gamma", "--number", "7") == 0
    capsys.readouterr()
    assert invoke("--human", "task", "list", "--project", "Gamma") == 0
    assert "7" not in _task_numbers(capsys.readouterr().out)
    assert invoke("--human", "task", "list", "--project", "Gamma", "--archive") == 0
    assert "7" in _task_numbers(capsys.readouterr().out)

    assert invoke("task", "restore", "--project", "Gamma", "--number", "7") == 0
    assert invoke("task", "delete", "--project", "Gamma", "--number", "7") == 0
    assert invoke("task", "get", "--project", "Gamma", "--number", "7") == 1
    assert "not found" in capsys.readouterr().err.lower()


def _task_numbers(table: str) -> list[str]:
    lines = [line for line in table.splitlines() if line.strip()]
    numbers: list[str] = []
    for line in lines[1:]:
        parts = line.split()
        if len(parts) >= 2:
            numbers.append(parts[1])
    return numbers


def test_task_search_table_has_project_column(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invoke("project", "create", "--name", "Alpha")
    invoke("project", "create", "--name", "Beta")
    invoke(
        "task",
        "create",
        "--project",
        "Alpha",
        "--number",
        "10",
        "--description",
        "needle in alpha",
    )
    invoke(
        "task",
        "create",
        "--project",
        "Beta",
        "--number",
        "20",
        "--description",
        "other",
    )
    capsys.readouterr()

    assert invoke("--human", "task", "search", "needle") == 0
    table = capsys.readouterr().out
    assert "PROJECT" in table
    assert "Alpha" in table
    assert "10" in table
    assert "needle in alpha" in table
    assert "Beta" not in table
    assert "20" not in table

    assert invoke("task", "search", "needle") == 0
    rows = json.loads(capsys.readouterr().out)
    assert invoke("task", "get", "--project", "Alpha", "--number", "10") == 0
    got = json.loads(capsys.readouterr().out)
    assert rows == [got]
    assert "partial" not in got
    assert "description_plain" not in got
    assert got["description"] == "needle in alpha"
    assert got["status"] == "active"


def test_task_search_archive_excludes_active(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invoke("project", "create", "--name", "Gamma")
    invoke(
        "task",
        "create",
        "--project",
        "Gamma",
        "--number",
        "7",
        "--description",
        "archived needle",
    )
    invoke("task", "archive", "--project", "Gamma", "--number", "7")
    capsys.readouterr()

    assert invoke("task", "search", "needle") == 0
    active = capsys.readouterr().out
    assert "7" not in active

    assert invoke("--human", "task", "search", "needle", "--archive") == 0
    archived = capsys.readouterr().out
    assert "PROJECT" in archived
    assert "Gamma" in archived
    assert "7" in archived


def test_search_json_one_hit_two_hits_and_empty(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invoke("project", "create", "--name", "Alpha")
    invoke("project", "create", "--name", "Beta")
    long_comment = "needle " + ("y" * 200)
    invoke(
        "task",
        "create",
        "--project",
        "Alpha",
        "--number",
        "1",
        "--description",
        "alpha text",
        "--comment",
        "needle lives in the first comment",
    )
    invoke(
        "task",
        "create",
        "--project",
        "Beta",
        "--number",
        "2",
        "--description",
        "beta text",
        "--comment",
        long_comment,
    )
    capsys.readouterr()

    assert invoke("task", "search", "no-such-token") == 0
    assert json.loads(capsys.readouterr().out) == []

    assert invoke("task", "search", "alpha text") == 0
    one = json.loads(capsys.readouterr().out)
    assert invoke("task", "get", "--project", "Alpha", "--number", "1") == 0
    got = json.loads(capsys.readouterr().out)
    assert one == [got]
    assert "partial" not in got

    assert invoke("task", "search", "needle") == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 2
    by_number = {row["number"]: row for row in rows}
    assert set(by_number) == {"1", "2"}
    for row in rows:
        assert row["partial"] is True
        assert "description" not in row
        assert "comment" not in row
        assert row["status"] == "active"
        assert row["source_status_label"] is None
    assert by_number["1"]["project"] == "Alpha"
    assert by_number["1"]["snippet"] == "needle lives in the first comment"
    assert by_number["2"]["snippet"] == long_comment[:160] + "…"
    assert len(by_number["2"]["snippet"]) == 161


def test_search_number_only_snippet_follows_list(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invoke("project", "create", "--name", "Alpha")
    invoke("project", "create", "--name", "Beta")
    invoke(
        "task",
        "create",
        "--project",
        "Alpha",
        "--number",
        "19",
        "--description",
        "alpha body",
        "--comment",
        "alpha note",
    )
    invoke(
        "task",
        "create",
        "--project",
        "Beta",
        "--number",
        "91",
        "--comment",
        "beta note only",
    )
    capsys.readouterr()
    assert invoke("task", "search", "9") == 0
    rows = json.loads(capsys.readouterr().out)
    by_number = {row["number"]: row for row in rows}
    assert by_number["19"]["partial"] is True
    assert by_number["19"]["snippet"] == "alpha body"
    assert by_number["91"]["snippet"] == "beta note only"


def test_create_and_update_read_one_stdin_body(
    isolated_app: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import io

    invoke("project", "create", "--name", "Alpha")
    capsys.readouterr()
    monkeypatch.setattr("sys.stdin", io.StringIO("desc from stdin\n"))
    assert (
        invoke(
            "task",
            "create",
            "--project",
            "Alpha",
            "--number",
            "1",
            "--description",
            "-",
        )
        == 0
    )
    capsys.readouterr()
    assert invoke("task", "get", "--project", "Alpha", "--number", "1") == 0
    created = json.loads(capsys.readouterr().out)
    assert created["description"] == "desc from stdin"
    assert created["comment"] == ""

    monkeypatch.setattr("sys.stdin", io.StringIO("comment from stdin\n"))
    assert (
        invoke(
            "task",
            "update",
            "--project",
            "Alpha",
            "--number",
            "1",
            "--comment",
            "-",
        )
        == 0
    )
    capsys.readouterr()
    assert invoke("task", "get", "--project", "Alpha", "--number", "1") == 0
    updated = json.loads(capsys.readouterr().out)
    assert updated["description"] == "desc from stdin"
    assert updated["comment"] == "comment from stdin"


def test_two_stdin_bodies_are_usage(
    isolated_app: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import io

    invoke("project", "create", "--name", "Alpha")
    invoke("task", "create", "--project", "Alpha", "--number", "1", "--description", "keep")
    capsys.readouterr()
    monkeypatch.setattr("sys.stdin", io.StringIO("should not be read"))
    assert (
        invoke(
            "task",
            "create",
            "--project",
            "Alpha",
            "--number",
            "2",
            "--description",
            "-",
            "--comment",
            "-",
        )
        == 2
    )
    err = json.loads(capsys.readouterr().err)
    assert err["code"] == "usage"
    assert invoke("task", "get", "--project", "Alpha", "--number", "2") == 1
    capsys.readouterr()

    monkeypatch.setattr("sys.stdin", io.StringIO("should not be read"))
    assert (
        invoke(
            "task",
            "update",
            "--project",
            "Alpha",
            "--number",
            "1",
            "--description",
            "-",
            "--comment",
            "-",
        )
        == 2
    )
    err = json.loads(capsys.readouterr().err)
    assert err["code"] == "usage"
    assert invoke("task", "get", "--project", "Alpha", "--number", "1") == 0
    kept = json.loads(capsys.readouterr().out)
    assert kept["description"] == "keep"


def test_task_search_without_query_is_usage(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert invoke("task", "search") == 2
    capsys.readouterr()


def test_hidden_and_archive_flags_are_exclusive(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invoke("project", "create", "--name", "Delta")
    capsys.readouterr()
    assert invoke("task", "list", "--project", "Delta", "--hidden", "--archive") == 2
    assert capsys.readouterr().err


def test_links_and_excel(isolated_app: Path, capsys: pytest.CaptureFixture[str]) -> None:
    invoke("project", "create", "--name", "Epsilon")
    invoke("task", "create", "--project", "Epsilon", "--number", "1")
    capsys.readouterr()

    assert (
        invoke(
            "link",
            "add",
            "--project",
            "Epsilon",
            "--number",
            "1",
            "--name",
            "docs",
            "--target",
            "https://example.com",
        )
        == 0
    )
    capsys.readouterr()
    assert invoke("link", "list", "--project", "Epsilon", "--number", "1") == 0
    listed = capsys.readouterr().out
    assert "docs" in listed
    assert "https://example.com" in listed

    dest = isolated_app / "out.xlsx"
    dest.write_bytes(b"old")
    assert invoke("task", "excel", "--project", "Epsilon", "--output", str(dest)) == 0
    capsys.readouterr()
    assert dest.is_file()
    assert dest.stat().st_size > 4

    assert invoke("link", "remove", "--project", "Epsilon", "--number", "1", "--name", "docs") == 0
    capsys.readouterr()
    assert invoke("--json", "link", "list", "--project", "Epsilon", "--number", "1") == 0
    assert json.loads(capsys.readouterr().out) == []


def test_json_not_found_error(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert invoke("--json", "task", "get", "--project", "Missing", "--number", "1") == 1
    payload = json.loads(capsys.readouterr().err)
    assert payload["code"] == "not_found"
    assert payload["error"]


def test_cannot_delete_project_with_active_tasks(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invoke("project", "create", "--name", "Busy")
    invoke("task", "create", "--project", "Busy", "--number", "1")
    capsys.readouterr()
    assert invoke("project", "delete", "--project", "Busy") == 1
    err = capsys.readouterr().err.lower()
    assert "активн" in err or "active" in err


def test_comment_set_replaces_field(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invoke("project", "create", "--name", "Notes")
    invoke("task", "create", "--project", "Notes", "--number", "1", "--comment", "old")
    capsys.readouterr()
    assert (
        invoke(
            "task",
            "comment",
            "set",
            "--project",
            "Notes",
            "--number",
            "1",
            "--text",
            "new only",
        )
        == 0
    )
    replaced = json.loads(capsys.readouterr().out)
    assert set(replaced) == {"project", "number", "comment"}
    assert replaced["comment"] == "new only"
    invoke("task", "get", "--project", "Notes", "--number", "1")
    payload = json.loads(capsys.readouterr().out)
    assert payload["comment"] == "new only"
    assert "old" not in payload["comment"]


def test_update_renames_number(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invoke("project", "create", "--name", "Rename")
    invoke("task", "create", "--project", "Rename", "--number", "10")
    capsys.readouterr()
    assert (
        invoke(
            "task",
            "update",
            "--project",
            "Rename",
            "--number",
            "10",
            "--new-number",
            "20",
            "--status",
            "in_progress",
        )
        == 0
    )
    capsys.readouterr()
    assert invoke("task", "get", "--project", "Rename", "--number", "20") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["workflow_status"] == "in_progress"
    assert invoke("task", "get", "--project", "Rename", "--number", "10") == 1


def test_spec_is_windowed_build() -> None:
    spec = Path(__file__).resolve().parents[1] / "TaskManager.spec"
    text = spec.read_text(encoding="utf-8")
    assert "console=False" in text
    assert "console=True" not in text


def test_cli_attaches_parent_console(monkeypatch: pytest.MonkeyPatch) -> None:
    attached: list[str] = []
    monkeypatch.setattr(
        "taskmanager.cli.console.attach_parent_console",
        lambda: attached.append("attach"),
    )
    monkeypatch.setattr("taskmanager.cli.run_cli", lambda _argv: 0)
    assert run(["taskmanager", "--help"]) == 0
    assert attached == ["attach"]


def test_gui_does_not_attach_parent_console(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> None:
        raise AssertionError("GUI must not AttachConsole")

    monkeypatch.setattr("taskmanager.cli.console.attach_parent_console", boom)
    monkeypatch.setattr("taskmanager.main.run_gui", lambda _argv: 0)
    assert run(["taskmanager"]) == 0


def test_attach_parent_console_noop_when_not_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from taskmanager.cli import console

    monkeypatch.setattr(console.sys, "platform", "linux")

    def boom() -> object:
        raise AssertionError("Windows console APIs must not run on Linux")

    monkeypatch.setattr(console, "_windows_kernel32", boom)
    monkeypatch.setattr(console, "_console_text_stream", boom)
    console.attach_parent_console()


def test_attach_parent_console_reopens_stdio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from taskmanager.cli import console

    monkeypatch.setattr(console.sys, "platform", "win32")
    attached: list[int] = []
    streams: list[str] = []

    class Kernel:
        def AttachConsole(self, pid: int) -> bool:
            attached.append(pid)
            return True

        def AllocConsole(self) -> bool:
            raise AssertionError("must not AllocConsole")

    def fake_stream(name: str):
        streams.append(name)
        return object()

    monkeypatch.setattr(console, "_windows_kernel32", lambda: Kernel())
    monkeypatch.setattr(console, "_console_text_stream", fake_stream)
    old_out, old_err = sys.stdout, sys.stderr
    try:
        console.attach_parent_console()
        assert attached == [console.ATTACH_PARENT_PROCESS]
        assert streams == ["CONOUT$", "CONOUT$"]
        assert sys.stdout is not old_out
        assert sys.stderr is not old_err
    finally:
        sys.stdout, sys.stderr = old_out, old_err


def test_attach_parent_console_skips_stdio_without_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from taskmanager.cli import console

    monkeypatch.setattr(console.sys, "platform", "win32")

    class Kernel:
        def AttachConsole(self, pid: int) -> bool:
            return False

        def AllocConsole(self) -> bool:
            raise AssertionError("must not AllocConsole")

    def boom(name: str):
        raise AssertionError(f"must not reopen {name} without a parent console")

    monkeypatch.setattr(console, "_windows_kernel32", lambda: Kernel())
    monkeypatch.setattr(console, "_console_text_stream", boom)
    old_out, old_err = sys.stdout, sys.stderr
    console.attach_parent_console()
    assert sys.stdout is old_out
    assert sys.stderr is old_err


def test_normalize_text_keeps_inner_blank_lines() -> None:
    from taskmanager.cli.output import normalize_text

    assert normalize_text("a  \n\nb\n\n") == "a\n\nb"
    assert normalize_text("a\n") == "a"
    assert normalize_text("\n\n") == ""


def test_help_with_json_flag_stays_argparse_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert invoke("--json", "--help") == 0
    out = capsys.readouterr().out
    assert "Usage:" in out
    assert not out.lstrip().startswith("{")


def test_cli_commands_do_not_touch_service_repo() -> None:
    text = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "taskmanager"
        / "cli"
        / "commands.py"
    ).read_text(encoding="utf-8")
    assert "service.repo" not in text


def test_readme_lists_cli_commands_and_help_caveat() -> None:
    text = Path(__file__).resolve().parents[1].joinpath("README.md").read_text(
        encoding="utf-8"
    )
    for fragment in (
        "task list --project",
        "project list",
        "task search",
        "--help-all",
        "--json",
        "Командной строкой поддерживаются",
        "проекты",
        "заявки",
        "комментарии",
        "ссылки",
        "экспорт в Excel",
    ):
        assert fragment in text


def test_source_host_not_built_for_task_list(
    isolated_app: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    invoke("project", "create", "--name", "P")
    capsys.readouterr()

    def boom(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("SourceHost must not be created")

    monkeypatch.setattr("taskmanager.cli.app._make_source_host", boom)
    assert invoke("task", "list", "--project", "P") == 0
    assert invoke("task", "search", "nothing") == 0
    assert invoke("project", "list") == 0


def test_source_help_uses_source_module_wording(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert invoke("source", "--help") == 0
    out = capsys.readouterr().out.lower()
    assert "source module" in out
    assert "plugin" not in out
    assert invoke("task", "source", "--help") == 0
    task_out = capsys.readouterr().out.lower()
    assert "source item" in task_out or "source" in task_out
    assert "plugin" not in task_out


def test_source_module_list_table_and_json(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from taskmanager.infrastructure.paths import default_db_path
    from taskmanager.infrastructure.sqlite_repo import SqliteRepository

    repo = SqliteRepository(default_db_path())
    try:
        repo.upsert_source_module(
            module_id="fake",
            display_name="Fake Module",
            enabled=True,
            installed_version="1.2.3",
        )
    finally:
        repo.close()

    assert invoke("--human", "source", "module", "list") == 0
    table = capsys.readouterr().out
    assert "ID" in table
    assert "fake" in table
    assert "Fake Module" in table
    for line in table.splitlines():
        assert line == line.rstrip()
    assert not table.endswith("\n\n")

    assert invoke("--json", "source", "module", "list") == 0
    rows = json.loads(capsys.readouterr().out)
    by_id = {row["id"]: row for row in rows}
    fake = by_id["fake"]
    assert fake["display_name"] == "Fake Module"
    assert fake["enabled"] is True
    assert fake["version"] == "1.2.3"
    assert fake["loaded"] is False
    assert "github_repo" not in fake
    assert "password" not in fake


def _seed_linked_task(isolated_app: Path, *, comment: str = "<b>keep me</b>") -> None:
    from taskmanager.infrastructure.paths import default_db_path
    from taskmanager.infrastructure.sqlite_repo import SqliteRepository
    from taskmanager.services.settings_service import SettingsStore
    from taskmanager.services.task_service import CreateTaskRequest, TaskService

    repo = SqliteRepository(default_db_path())
    try:
        repo.upsert_source_module(
            module_id="fake", enabled=True, display_name="Fake"
        )
        service = TaskService(repo, SettingsStore(isolated_app / "settings.json").load())
        project = service.create_project("Src")
        service.create_task(
            CreateTaskRequest(
                project_id=project.id,  # type: ignore[arg-type]
                number="9",
                description="old",
                comment=comment,
                create_folder=False,
                source_module_id="fake",
                external_id="ext-9",
                source_label="Fake",
                source_status_id="10",
                source_status_label="Старое",
            )
        )
    finally:
        repo.close()


def test_task_source_by_module_calls_get_item_without_project(
    isolated_app: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from taskmanager.services.source_host import SourceHost
    from taskmanager.services.source_protocol import SourceDraft, SourceFileMeta

    draft = SourceDraft(
        external_id="ext-9",
        number="9",
        description="live from source",
        priority=3,
        links=[("Razr", "https://example/9")],
        files=[SourceFileMeta(file_id="f1", name="a.pdf")],
        source_label="Fake",
        source_status_id="3",
        source_status_label="В работе",
    )
    calls: list[tuple[str, str]] = []

    def fake_host(repo, settings, service):
        host = SourceHost(repo, settings, service, modules_base=isolated_app)

        def get_item(module_id: str, external_id: str):
            calls.append((module_id, external_id))
            return draft

        host.get_item = get_item  # type: ignore[method-assign]
        return host

    monkeypatch.setattr("taskmanager.cli.app._make_source_host", fake_host)
    assert (
        invoke("task", "source", "--module", "fake", "--external-id", "ext-9") == 0
    )
    assert calls == [("fake", "ext-9")]
    payload = json.loads(capsys.readouterr().out)
    assert payload["external_id"] == "ext-9"
    assert payload["description"] == "live from source"
    assert payload["description_plain"] == "live from source"
    assert payload["files"] == [{"file_id": "f1", "name": "a.pdf"}]
    assert payload["links"] == [{"name": "Razr", "target": "https://example/9"}]


def test_task_source_without_address_is_usage(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert invoke("task", "source") == 2
    capsys.readouterr()


def test_task_source_refresh_without_project_is_usage(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert invoke("task", "source", "refresh") == 2
    err = capsys.readouterr().err.lower()
    assert "project" in err or "usage" in err or "required" in err


def test_task_source_refresh_rejects_module_flags(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invoke("project", "create", "--name", "Src")
    invoke("task", "create", "--project", "Src", "--number", "9")
    capsys.readouterr()
    assert (
        invoke(
            "task",
            "source",
            "refresh",
            "--project",
            "Src",
            "--number",
            "9",
            "--module",
            "fake",
            "--external-id",
            "ext-9",
        )
        == 2
    )
    capsys.readouterr()


def test_task_source_without_link_exits_one(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invoke("project", "create", "--name", "Alpha")
    invoke("task", "create", "--project", "Alpha", "--number", "1")
    capsys.readouterr()
    assert invoke("task", "source", "--project", "Alpha", "--number", "1") == 1
    err = capsys.readouterr().err.lower()
    assert "source" in err or "источник" in err


def test_task_source_returns_live_draft_json(
    isolated_app: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from taskmanager.services.source_host import SourceHost
    from taskmanager.services.source_protocol import SourceDraft, SourceFileMeta

    _seed_linked_task(isolated_app)
    draft = SourceDraft(
        external_id="ext-9",
        number="9",
        description="live from source",
        priority=3,
        links=[("Razr", "https://example/9")],
        files=[SourceFileMeta(file_id="f1", name="a.pdf")],
        source_label="Fake",
        source_status_id="3",
        source_status_label="В работе",
    )

    def fake_host(repo, settings, service):
        host = SourceHost(repo, settings, service, modules_base=isolated_app)
        host.get_item = lambda _mid, _eid: draft  # type: ignore[method-assign]
        return host

    monkeypatch.setattr("taskmanager.cli.app._make_source_host", fake_host)
    assert invoke("task", "source", "--project", "Src", "--number", "9") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["external_id"] == "ext-9"
    assert payload["description"] == "live from source"
    assert payload["description_plain"] == "live from source"
    assert payload["files"] == [{"file_id": "f1", "name": "a.pdf"}]
    assert payload["links"] == [{"name": "Razr", "target": "https://example/9"}]

    assert invoke("task", "get", "--project", "Src", "--number", "9") == 0
    stored = json.loads(capsys.readouterr().out)
    assert stored["description"] == "old"


def test_task_source_diverging_addresses_exit_one(
    isolated_app: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from taskmanager.services.source_host import SourceHost
    from taskmanager.services.source_protocol import SourceDraft

    _seed_linked_task(isolated_app)

    def fake_host(repo, settings, service):
        host = SourceHost(repo, settings, service, modules_base=isolated_app)
        host.get_item = lambda _mid, _eid: SourceDraft(  # type: ignore[method-assign]
            external_id="other",
            number="9",
            description="should not run",
        )
        return host

    monkeypatch.setattr("taskmanager.cli.app._make_source_host", fake_host)
    assert (
        invoke(
            "task",
            "source",
            "--project",
            "Src",
            "--number",
            "9",
            "--module",
            "other",
            "--external-id",
            "ext-other",
        )
        == 1
    )
    err = capsys.readouterr().err.lower()
    assert "match" in err or "diverg" in err or "source" in err


def test_task_source_refresh_keeps_comment(
    isolated_app: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import dataclass

    from taskmanager.services.settings_service import SourceModuleConfig
    from taskmanager.services.source_host import LoadedSource, SourceHost
    from taskmanager.services.source_protocol import SourceDraft, SourceListPage

    @dataclass
    class FakeModule:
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

        def download_files(self, external_id, dest_dir, existing_names=None):
            return []

    _seed_linked_task(isolated_app, comment="<b>keep me</b>")
    draft = SourceDraft(
        external_id="ext-9",
        number="9",
        description="from source",
        priority=0,
        links=[],
        files=[],
        source_label="Fake",
        source_status_id="3",
        source_status_label="В работе",
    )

    def fake_host(repo, settings, service):
        host = SourceHost(repo, settings, service, modules_base=isolated_app)
        host._by_id["fake"] = LoadedSource(
            config=SourceModuleConfig(
                module_id="fake", enabled=True, display_name="Fake"
            ),
            manifest=None,
            module=FakeModule(draft=draft),
            load_error=None,
        )
        monkeypatch.setattr(host, "get_credentials", lambda _mid: ("u", "p"))
        return host

    monkeypatch.setattr("taskmanager.cli.app._make_source_host", fake_host)
    assert invoke("task", "source", "refresh", "--project", "Src", "--number", "9") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["comment"] == "<b>keep me</b>"
    assert "from source" in payload["description"]
    assert payload["priority"] == 0
    assert payload["source_status_label"] == "В работе"


def test_task_list_status_is_display_status(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invoke("project", "create", "--name", "W")
    invoke(
        "task",
        "create",
        "--project",
        "W",
        "--number",
        "1",
        "--status",
        "in_progress",
    )
    capsys.readouterr()
    assert invoke("--human", "task", "list", "--project", "W") == 0
    table = capsys.readouterr().out
    assert "В работе" in table
    assert "SNIPPET" in table
    for line in table.splitlines():
        assert line == line.rstrip()
    assert not table.endswith("\n\n")

    assert invoke("task", "list", "--project", "W") == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["partial"] is True
    assert rows[0]["status"] == "active"
    assert rows[0]["workflow_status"] == "in_progress"
    assert "project" not in rows[0]
    assert "description" not in rows[0]
    assert "comment" not in rows[0]

    assert invoke("task", "get", "--project", "W", "--number", "1") == 0
    got = json.loads(capsys.readouterr().out)
    assert got["status"] == "active"
    assert got["workflow_status"] == "in_progress"
    assert "partial" not in got

    invoke("task", "archive", "--project", "W", "--number", "1")
    capsys.readouterr()
    assert invoke("task", "list", "--project", "W", "--archive") == 0
    archived = json.loads(capsys.readouterr().out)
    assert archived[0]["status"] == "archived"
    assert archived[0]["partial"] is True
    assert archived[0]["workflow_status"] == "in_progress"


def test_json_comment_keeps_inner_blank_lines(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invoke("project", "create", "--name", "T")
    invoke(
        "task",
        "create",
        "--project",
        "T",
        "--number",
        "1",
        "--comment",
        "para1\n\npara2\n\n",
    )
    capsys.readouterr()
    assert invoke("task", "get", "--project", "T", "--number", "1") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["comment"] == "para1\n\npara2"


def test_unknown_workflow_status_is_usage(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    invoke("project", "create", "--name", "T")
    capsys.readouterr()
    assert invoke("task", "create", "--project", "T", "--status", "archived") == 2
    assert capsys.readouterr().err


# Valid 1x1 RGB PNG (same fixture as GUI extract tests).
_PNG_1x1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
    "0000000c49444154789c63f8cfc0000003010100c9fe92ef0000000049454e44ae426082"
)
_PNG_HEX = _PNG_1x1.hex()
_IMAGE_SUFFIXES = {".png", ".jpeg", ".jpg", ".gif", ".webp", ".pdf"}


def _image_files(root: Path) -> set[Path]:
    return {
        p
        for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in _IMAGE_SUFFIXES
    }


def _seed_html_task(
    isolated_app: Path,
    *,
    description: str,
    comment: str = "",
    number: str = "1",
    project: str = "Pics",
    create_folder: bool = False,
) -> None:
    from taskmanager.infrastructure.paths import default_db_path
    from taskmanager.infrastructure.sqlite_repo import SqliteRepository
    from taskmanager.services.settings_service import SettingsStore
    from taskmanager.services.task_service import CreateTaskRequest, TaskService

    repo = SqliteRepository(default_db_path())
    try:
        service = TaskService(repo, SettingsStore(isolated_app / "settings.json").load())
        proj = service.create_project(project)
        service.create_task(
            CreateTaskRequest(
                project_id=proj.id,  # type: ignore[arg-type]
                number=number,
                description=description,
                comment=comment,
                create_folder=create_folder,
            )
        )
    finally:
        repo.close()


def test_cli_file_image_marker_from_html_not_sqlite_column(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    png = isolated_app / "work" / ".images" / "hash.png"
    png.parent.mkdir(parents=True)
    png.write_bytes(b"png")
    uri = png.resolve().as_uri()
    html = f'<p>see</p><a href="{uri}"><img src="{uri}"></a>'
    _seed_html_task(isolated_app, description=html, comment=html)
    marker = f"[image: {png.resolve()}]"

    from taskmanager.domain import html_to_plain

    stored_plain = html_to_plain(html)
    assert "\ufffc" in stored_plain
    assert marker not in stored_plain

    assert invoke("task", "get", "--project", "Pics", "--number", "1") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["description"] == html
    assert payload["comment"] == html
    assert "description_plain" not in payload
    assert "comment_plain" not in payload
    assert "\ufffc" not in payload["description"]
    assert "\ufffc" not in payload["comment"]

    assert invoke("task", "list", "--project", "Pics") == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows[0]["partial"] is True
    assert rows[0]["snippet"].startswith("<p>see</p>")
    assert "\ufffc" not in rows[0]["snippet"]
    assert "description" not in rows[0]

    assert invoke("task", "search", "see") == 0
    found = json.loads(capsys.readouterr().out)
    assert found == [payload]


def test_cli_disk_path_image_marker(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    png = isolated_app / "work" / ".images" / "on-disk.png"
    png.parent.mkdir(parents=True)
    png.write_bytes(b"png")
    html = f'<p>disk</p><img src="{png.resolve()}">'
    _seed_html_task(isolated_app, description=html)
    marker = f"[image: {png.resolve()}]"
    assert invoke("task", "get", "--project", "Pics", "--number", "1") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["description"] == html
    assert "description_plain" not in payload


def test_cli_hex_dump_becomes_bare_marker_without_writing(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import base64

    png_b64 = base64.b64encode(_PNG_1x1).decode("ascii")
    description = f"<p>see {_PNG_HEX}</p>"
    comment = f"<p>note {png_b64}</p>"
    written_before = _image_files(isolated_app)
    _seed_html_task(isolated_app, description=description, comment=comment)

    assert invoke("task", "get", "--project", "Pics", "--number", "1") == 0
    payload = json.loads(capsys.readouterr().out)
    assert "[image]" in payload["description"]
    assert "[image]" in payload["comment"]
    assert "89504e47" not in payload["description"].casefold()
    assert "89504e47" not in payload["comment"].casefold()
    assert "data:" not in payload["description"]
    assert "iVBORw0KGgo" not in payload["comment"]
    assert "description_plain" not in payload
    assert "comment_plain" not in payload
    assert _image_files(isolated_app) == written_before

    assert invoke("task", "list", "--project", "Pics") == 0
    rows = json.loads(capsys.readouterr().out)
    assert "[image]" in rows[0]["snippet"]
    assert "89504e47" not in rows[0]["snippet"].casefold()
    assert "iVBORw0KGgo" not in rows[0]["snippet"]

    assert invoke("task", "search", "see") == 0
    found = json.loads(capsys.readouterr().out)
    assert found == [payload]


def test_cli_hex_dump_uses_existing_task_image_without_writing(
    isolated_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import hashlib

    from taskmanager.services.inline_images import IMAGES_DIR_NAME

    description = f"<p>see {_PNG_HEX}</p>"
    _seed_html_task(isolated_app, description=description, create_folder=True)
    png = (
        isolated_app
        / "work"
        / "Pics"
        / "1"
        / IMAGES_DIR_NAME
        / f"{hashlib.sha256(_PNG_1x1).hexdigest()}.png"
    )
    png.parent.mkdir(parents=True)
    png.write_bytes(_PNG_1x1)
    mtime = png.stat().st_mtime_ns
    marker = f"[image: {png.resolve()}]"

    assert invoke("task", "get", "--project", "Pics", "--number", "1") == 0
    payload = json.loads(capsys.readouterr().out)
    assert marker in payload["description"]
    assert "89504e47" not in payload["description"].casefold()
    assert "description_plain" not in payload
    assert png.read_bytes() == _PNG_1x1
    assert png.stat().st_mtime_ns == mtime


def test_cli_source_live_image_is_bare_marker_without_download(
    isolated_app: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64

    from taskmanager.services.source_host import SourceHost
    from taskmanager.services.source_protocol import SourceDraft, SourceFileMeta

    png_b64 = base64.b64encode(_PNG_1x1).decode("ascii")
    html = (
        f"<p>live {_PNG_HEX}</p>"
        f'<img src="data:image/png;base64,{png_b64}">'
        '<img src="https://example.com/a.png">'
    )
    files = [SourceFileMeta(file_id="f1", name="a.pdf")]
    draft = SourceDraft(
        external_id="ext-9",
        number="9",
        description=html,
        priority=3,
        links=[],
        files=list(files),
        source_label="Fake",
        source_status_id="3",
        source_status_label="В работе",
    )
    written_before = _image_files(isolated_app)

    def fake_host(repo, settings, service):
        host = SourceHost(repo, settings, service, modules_base=isolated_app)

        def get_item(module_id: str, external_id: str):
            return draft

        def download_files(*_a, **_k):
            raise AssertionError("CLI source must not download images")

        host.get_item = get_item  # type: ignore[method-assign]
        host.download_files = download_files  # type: ignore[attr-defined]
        return host

    monkeypatch.setattr("taskmanager.cli.app._make_source_host", fake_host)
    assert (
        invoke("task", "source", "--module", "fake", "--external-id", "ext-9") == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert "[image]" in payload["description"]
    assert "89504e47" not in payload["description"].casefold()
    assert "data:" not in payload["description"]
    assert payload["description_plain"] == "live [image] [image] [image]"
    assert payload["files"] == [{"file_id": "f1", "name": "a.pdf"}]
    assert draft.files == files
    assert _image_files(isolated_app) == written_before

