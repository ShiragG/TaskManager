from __future__ import annotations

import os
import platform
import subprocess
import sys
import webbrowser
from pathlib import Path


class PlatformOpenError(Exception):
    """Raised when a link or path cannot be opened."""


class NoDefaultProgramError(PlatformOpenError):
    """The file exists, but no application is registered to open it."""


_NO_HANDLER_MARKERS = (
    "no method available",
    "no application",
    "no default application",
    "no registered handler",
)


def open_target(target: str) -> None:
    """Open a URL, directory, or file with the system default handler."""
    if target.startswith(("http://", "https://")):
        webbrowser.open(target)
        return

    path = Path(target).expanduser()
    try:
        path = path.resolve(strict=False)
    except OSError as exc:
        raise PlatformOpenError(f"Не удаётся открыть ссылку: {target}") from exc

    if path.is_dir():
        _open_path(path)
        return
    if path.is_file():
        _open_path(path)
        return

    raise PlatformOpenError(f"Не удаётся открыть ссылку: {target}")


def _open_env() -> dict[str, str]:
    """Env for child processes; strip PyInstaller/Qt paths that break xdg-open."""
    env = os.environ.copy()
    if getattr(sys, "frozen", False):
        for key in (
            "LD_LIBRARY_PATH",
            "QT_PLUGIN_PATH",
            "QML2_IMPORT_PATH",
            "PYTHONHOME",
            "PYTHONPATH",
        ):
            env.pop(key, None)
    return env


def _open_path(path: Path) -> None:
    system = platform.system()
    try:
        if system == "Windows":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif system == "Darwin":
            subprocess.Popen(["open", str(path)], start_new_session=True)
        else:
            subprocess.Popen(
                ["xdg-open", str(path)],
                env=_open_env(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
    except OSError as exc:
        raise PlatformOpenError(f"Не удаётся открыть: {path}\n{exc}") from exc


def _handler_missing(details: str) -> bool:
    lowered = details.lower()
    return any(marker in lowered for marker in _NO_HANDLER_MARKERS)


def open_file(path: Path) -> None:
    """Open an existing file with the default application.

    Raises NoDefaultProgramError when nothing is registered for the file.
    Raises PlatformOpenError for every other failure.
    """
    if not path.is_file():
        raise PlatformOpenError(f"Не удаётся открыть: {path}")
    system = platform.system()
    if system == "Windows":
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except OSError as exc:
            # 1155: ERROR_NO_ASSOCIATION
            if getattr(exc, "winerror", None) == 1155:
                raise NoDefaultProgramError(f"Не удаётся открыть: {path}") from exc
            raise PlatformOpenError(f"Не удаётся открыть: {path}\n{exc}") from exc
        return
    command = ["open", str(path)] if system == "Darwin" else ["xdg-open", str(path)]
    try:
        completed = subprocess.run(
            command,
            env=_open_env(),
            capture_output=True,
            text=True,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise NoDefaultProgramError(f"Не удаётся открыть: {path}") from exc
    except OSError as exc:
        raise PlatformOpenError(f"Не удаётся открыть: {path}\n{exc}") from exc
    if completed.returncode == 0:
        return
    details = "\n".join(
        part.strip()
        for part in (completed.stderr or "", completed.stdout or "")
        if part.strip()
    )
    # xdg-open: 3 = required tool missing, 4 = the action failed (no handler).
    if completed.returncode in (3, 4) or _handler_missing(details):
        raise NoDefaultProgramError(f"Не удаётся открыть: {path}")
    message = f"Не удаётся открыть: {path}"
    if details:
        message = f"{message}\n{details}"
    raise PlatformOpenError(message)


def open_with_program(program: str, path: Path) -> None:
    """Open ``path`` with ``program`` for this one file. The choice is not stored."""
    try:
        subprocess.Popen(
            [program, str(path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as exc:
        raise PlatformOpenError(f"Не удаётся открыть: {path}\n{exc}") from exc
