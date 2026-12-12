"""Run a blocking call off the UI thread so Cancel can close its socket."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


def run_interruptible(
    fn: Callable[[], T],
    *,
    abort: Callable[[], None],
    cancelled: Callable[[], bool],
    pump: Callable[[], None],
    join_slice: float = 0.05,
) -> T:
    """Call ``fn`` on a worker thread.

    ``pump`` runs on the caller thread while ``fn`` is in progress, so a Cancel
    button can set ``cancelled`` and ``abort`` closes the socket. The caller
    gets the result or the worker's exception only after that thread has stopped.
    """
    box: dict[str, object] = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=target, name="taskmanager-io", daemon=False)
    thread.start()
    try:
        while thread.is_alive():
            pump()
            if cancelled():
                _abort(abort)
            thread.join(join_slice)
    finally:
        if thread.is_alive():
            _abort(abort)
            thread.join()
    error = box.get("error")
    if isinstance(error, BaseException):
        raise error
    return box["value"]  # type: ignore[return-value]


def _abort(abort: Callable[[], None]) -> None:
    try:
        abort()
    except Exception:
        logger.exception("abort failed")
