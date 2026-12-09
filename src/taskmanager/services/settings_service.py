from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from taskmanager.domain import WorkflowStatus
from taskmanager.infrastructure.event_sounds import parse_event_sound_path
from taskmanager.infrastructure.paths import resolve_work_dir
from taskmanager.services.hotkeys import default_hotkeys_copy, normalize_hotkeys
from taskmanager.services.source_protocol import AUTH_PASSWORD, KNOWN_AUTH_METHODS


DEFAULT_COLORS = {
    "Белый": "#ffffff",
    "Красный": "#ff0000",
    "Зелёный": "#99ff66",
    "Жёлтый": "#ffff00",
}

BASE_COLOR_NAMES = frozenset(DEFAULT_COLORS.keys())

THEME_LIGHT = "light"
THEME_DARK = "dark"
THEME_SYSTEM = "system"
THEME_MODES = frozenset({THEME_LIGHT, THEME_DARK, THEME_SYSTEM})

SNOOZE_MINUTES: tuple[int, ...] = (1, 5, 10, 15, 30, 60, 120, 180)
SNOOZE_LABELS: dict[int, str] = {
    1: "1 мин",
    5: "5 мин",
    10: "10 мин",
    15: "15 мин",
    30: "30 мин",
    60: "1 ч",
    120: "2 ч",
    180: "3 ч",
}
DEFAULT_SNOOZE_MINUTES = 15

CALENDAR_VIEW_COMPACT = "compact"
CALENDAR_VIEW_WEEK = "week"
CALENDAR_VIEWS = frozenset({CALENDAR_VIEW_COMPACT, CALENDAR_VIEW_WEEK})

PROJECT_DISPLAY_TABS = "tabs"
PROJECT_DISPLAY_DROPDOWN = "dropdown"
PROJECT_DISPLAY_MODES = frozenset({PROJECT_DISPLAY_TABS, PROJECT_DISPLAY_DROPDOWN})

DEFAULT_NON_MODAL_EDITOR_LIMIT = 10
NON_MODAL_EDITOR_LIMIT_MAX = 50

IMAGE_PREVIEW_SMALL = 240
IMAGE_PREVIEW_MEDIUM = 480
IMAGE_PREVIEW_ORIGINAL = 0
IMAGE_PREVIEW_WIDTHS = frozenset(
    {IMAGE_PREVIEW_SMALL, IMAGE_PREVIEW_MEDIUM, IMAGE_PREVIEW_ORIGINAL}
)
DEFAULT_IMAGE_PREVIEW_WIDTH = IMAGE_PREVIEW_MEDIUM


def parse_snooze_minutes(value: Any) -> int:
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return DEFAULT_SNOOZE_MINUTES
    if minutes in SNOOZE_MINUTES:
        return minutes
    return DEFAULT_SNOOZE_MINUTES


def parse_calendar_view(value: Any) -> str:
    if value in CALENDAR_VIEWS:
        return str(value)
    return CALENDAR_VIEW_COMPACT


def parse_project_display_mode(value: Any) -> str:
    if value in PROJECT_DISPLAY_MODES:
        return str(value)
    return PROJECT_DISPLAY_DROPDOWN


def parse_non_modal_editor_limit(value: Any) -> int:
    try:
        limit = int(value)
    except (TypeError, ValueError):
        return DEFAULT_NON_MODAL_EDITOR_LIMIT
    return max(1, min(limit, NON_MODAL_EDITOR_LIMIT_MAX))


def parse_image_preview_width(value: Any) -> int:
    try:
        width = int(value)
    except (TypeError, ValueError):
        return DEFAULT_IMAGE_PREVIEW_WIDTH
    if width in IMAGE_PREVIEW_WIDTHS:
        return width
    return DEFAULT_IMAGE_PREVIEW_WIDTH


def parse_splitter_sizes(value: Any) -> list[int]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return []
    try:
        first = int(value[0])
        second = int(value[1])
    except (TypeError, ValueError):
        return []
    if first < 1 or second < 1:
        return []
    return [first, second]


@dataclass
class SourceModuleConfig:
    """Per-module registry row (credentials live encrypted in SQLite)."""

    github_repo: str = ""
    enabled: bool = False
    module_id: str = ""
    display_name: str = ""
    installed_version: str = ""
    login: str = ""  # mirrored for UI convenience; password never stored here
    auth_method: str = AUTH_PASSWORD  # selected auth method (see source_protocol)
    update_asset_name: str = ""
    update_asset_pattern: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "github_repo": self.github_repo,
            "enabled": self.enabled,
            "module_id": self.module_id,
            "display_name": self.display_name,
            "installed_version": self.installed_version,
            "login": self.login,
            "auth_method": self.auth_method,
            "update_asset_name": self.update_asset_name,
            "update_asset_pattern": self.update_asset_pattern,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SourceModuleConfig:
        update = data.get("update") if isinstance(data.get("update"), dict) else {}
        return cls(
            github_repo=str(data.get("github_repo") or ""),
            enabled=bool(data.get("enabled", False)),
            module_id=str(data.get("module_id") or ""),
            display_name=str(data.get("display_name") or ""),
            installed_version=str(data.get("installed_version") or ""),
            login=str(data.get("login") or ""),
            auth_method=(
                str(data.get("auth_method") or AUTH_PASSWORD)
                if (data.get("auth_method") or AUTH_PASSWORD) in KNOWN_AUTH_METHODS
                else AUTH_PASSWORD
            ),
            update_asset_name=str(
                data.get("update_asset_name") or update.get("asset_name") or ""
            ),
            update_asset_pattern=str(
                data.get("update_asset_pattern") or update.get("asset_pattern") or ""
            ),
        )


def parse_source_module_configs(raw: Any) -> list[SourceModuleConfig]:
    modules: list[SourceModuleConfig] = []
    if not isinstance(raw, list):
        return modules
    for item in raw:
        if isinstance(item, dict):
            modules.append(SourceModuleConfig.from_dict(item))
        elif isinstance(item, SourceModuleConfig):
            modules.append(item)
    return modules


_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def _normalize_hex_color(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) < 2 or text[0] != "#":
        return None
    raw = text[1:]
    if len(raw) == 3 and all(ch in _HEX_DIGITS for ch in raw):
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) != 6 or any(ch not in _HEX_DIGITS for ch in raw):
        return None
    return f"#{raw.lower()}"


def _clean_color_map(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    colors: dict[str, str] = {}
    for key, value in raw.items():
        status_id = str(key).strip()
        if not status_id:
            continue
        color = _normalize_hex_color(value)
        if color:
            colors[status_id] = color
    return colors


_WORKFLOW_STATUS_IDS = frozenset(status.value for status in WorkflowStatus)


def parse_workflow_status_colors(raw: Any) -> dict[str, str]:
    """Keep only the five workflow status ids that have a real #rrggbb color."""
    return {
        status_id: color
        for status_id, color in _clean_color_map(raw).items()
        if status_id in _WORKFLOW_STATUS_IDS
    }


def workflow_status_mark_color(
    enabled: bool,
    colors: dict[str, str],
    status: str | WorkflowStatus | None,
) -> str | None:
    """Hex for a workflow status mark, or None when highlight is off or unset."""
    if enabled is not True:
        return None
    if isinstance(status, WorkflowStatus):
        key = status.value
    else:
        key = str(status or "").strip()
    if not key:
        return None
    return colors.get(key) or None


def _clean_label_map(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    labels: dict[str, str] = {}
    for key, value in raw.items():
        status_id = str(key).strip()
        if not status_id or not isinstance(value, str):
            continue
        text = value.strip()
        if text:
            labels[status_id] = text
    return labels


@dataclass
class SourceStatusHighlight:
    """Per-module status marks: on/off, status id → #rrggbb, and last labels."""

    enabled: bool = False
    colors: dict[str, str] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            self.enabled = False
        self.colors = _clean_color_map(self.colors)
        self.labels = _clean_label_map(self.labels)


def parse_source_status_highlights(raw: Any) -> dict[str, SourceStatusHighlight]:
    """Drop empty module entries and anything that is not a color or a label."""
    if not isinstance(raw, dict):
        return {}
    result: dict[str, SourceStatusHighlight] = {}
    for key, item in raw.items():
        module_id = str(key).strip()
        if not module_id:
            continue
        if isinstance(item, SourceStatusHighlight):
            enabled: Any = item.enabled
            colors: Any = item.colors
            labels: Any = item.labels
        elif isinstance(item, dict):
            enabled = item.get("enabled", False)
            colors = item.get("colors")
            labels = item.get("labels")
        else:
            continue
        entry = SourceStatusHighlight(
            enabled=enabled if isinstance(enabled, bool) else False,
            colors=colors if isinstance(colors, dict) else {},
            labels=labels if isinstance(labels, dict) else {},
        )
        if not entry.enabled and not entry.colors and not entry.labels:
            continue
        result[module_id] = entry
    return result


def source_status_mark_color(
    highlights: dict[str, SourceStatusHighlight],
    module_id: str | None,
    status_id: str | None,
) -> str | None:
    """Hex for a source status mark, or None when that module's highlight is off."""
    mid = (module_id or "").strip()
    sid = (status_id or "").strip()
    if not mid or not sid:
        return None
    entry = highlights.get(mid)
    if entry is None or not entry.enabled:
        return None
    return entry.colors.get(sid) or None


@dataclass
class Settings:
    work_dir: str = "Working directory"
    template_name: str = ".template"
    archive_name: str = ".archive"
    highlight_warnings: bool = True
    warning_color: str = "#ff0000"
    warning_lead_days: int = 1
    create_notes_file: bool = False
    create_task_folder: bool = True
    autonumber_on_create: bool = False
    show_priority_colors: bool = True
    keep_priority_on_source_refresh: bool = False
    debug_logging: bool = False
    theme_mode: str = THEME_SYSTEM
    event_sound_enabled: bool = True
    event_sound_path: str = ""
    event_os_notification: bool = True
    event_snooze_minutes: int = DEFAULT_SNOOZE_MINUTES
    check_updates_on_startup: bool = True
    check_module_updates_on_startup: bool = True
    last_seen_version: str = ""
    calendar_view: str = CALENDAR_VIEW_COMPACT
    calendar_week_splitter: list[int] = field(default_factory=list)
    calendar_compact_splitter: list[int] = field(default_factory=list)
    calendar_day_pane_open: bool = False
    image_preview_width: int = DEFAULT_IMAGE_PREVIEW_WIDTH
    show_in_tray: bool = True
    colors: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_COLORS))
    highlight_workflow_statuses: bool = False
    workflow_status_colors: dict[str, str] = field(default_factory=dict)
    source_status_highlights: dict[str, SourceStatusHighlight] = field(
        default_factory=dict
    )
    hotkeys: dict[str, str] = field(default_factory=default_hotkeys_copy)
    project_display_mode: str = PROJECT_DISPLAY_DROPDOWN
    non_modal_editor_limit: int = DEFAULT_NON_MODAL_EDITOR_LIMIT

    def __post_init__(self) -> None:
        self.highlight_workflow_statuses = self.highlight_workflow_statuses is True
        self.workflow_status_colors = parse_workflow_status_colors(
            self.workflow_status_colors
        )

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["hotkeys"] = normalize_hotkeys(self.hotkeys)
        data["highlight_workflow_statuses"] = self.highlight_workflow_statuses is True
        data["workflow_status_colors"] = parse_workflow_status_colors(
            self.workflow_status_colors
        )
        data["source_status_highlights"] = {
            module_id: {
                "enabled": entry.enabled,
                "colors": dict(entry.colors),
                "labels": dict(entry.labels),
            }
            for module_id, entry in parse_source_status_highlights(
                self.source_status_highlights
            ).items()
        }
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Settings:
        defaults = cls()
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        merged = defaults.to_dict()
        for key, value in data.items():
            if key in known:
                merged[key] = value
        if merged.get("theme_mode") not in THEME_MODES:
            merged["theme_mode"] = THEME_SYSTEM
        raw_hotkeys = merged.get("hotkeys")
        merged["hotkeys"] = normalize_hotkeys(
            raw_hotkeys if isinstance(raw_hotkeys, dict) else None
        )
        merged["event_sound_enabled"] = bool(merged.get("event_sound_enabled", True))
        merged["event_sound_path"] = parse_event_sound_path(
            merged.get("event_sound_path")
        )
        merged["event_os_notification"] = bool(merged.get("event_os_notification", True))
        merged["event_snooze_minutes"] = parse_snooze_minutes(
            merged.get("event_snooze_minutes")
        )
        merged["check_updates_on_startup"] = bool(
            merged.get("check_updates_on_startup", True)
        )
        merged["check_module_updates_on_startup"] = bool(
            merged.get("check_module_updates_on_startup", True)
        )
        raw_seen = merged.get("last_seen_version", "")
        merged["last_seen_version"] = raw_seen.strip() if isinstance(raw_seen, str) else ""
        merged["calendar_view"] = parse_calendar_view(merged.get("calendar_view"))
        merged["calendar_week_splitter"] = parse_splitter_sizes(
            merged.get("calendar_week_splitter")
        )
        merged["calendar_compact_splitter"] = parse_splitter_sizes(
            merged.get("calendar_compact_splitter")
        )
        merged["calendar_day_pane_open"] = bool(
            merged.get("calendar_day_pane_open", False)
        )
        merged["image_preview_width"] = parse_image_preview_width(
            merged.get("image_preview_width")
        )
        merged["show_in_tray"] = bool(merged.get("show_in_tray", True))
        merged["keep_priority_on_source_refresh"] = bool(
            merged.get("keep_priority_on_source_refresh", False)
        )
        merged["highlight_workflow_statuses"] = (
            merged.get("highlight_workflow_statuses") is True
        )
        merged["workflow_status_colors"] = parse_workflow_status_colors(
            merged.get("workflow_status_colors")
        )
        merged["source_status_highlights"] = parse_source_status_highlights(
            merged.get("source_status_highlights")
        )
        merged["project_display_mode"] = parse_project_display_mode(
            merged.get("project_display_mode")
        )
        merged["non_modal_editor_limit"] = parse_non_modal_editor_limit(
            merged.get("non_modal_editor_limit")
        )
        return cls(**merged)


class SettingsStore:
    """Load/save settings.json at a given path (default: ./settings.json)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or Path("settings.json")
        # One-shot migration from legacy settings.json source_modules list.
        self.pending_source_module_migration: list[SourceModuleConfig] = []

    def load(self) -> Settings:
        if not self.path.is_file():
            settings = Settings.from_dict({})
            self.pending_source_module_migration = []
            self.save(settings)
            self._ensure_work_dir(settings)
            return settings

        with self.path.open(encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            raw = {}
        # Key order and trailing whitespace are not a difference: compare values.
        had_source_modules = "source_modules" in raw
        self.pending_source_module_migration = parse_source_module_configs(
            raw.pop("source_modules", None)
        )
        settings = Settings.from_dict(raw)
        if had_source_modules or settings.to_dict() != raw:
            self.save(settings)
        self._ensure_work_dir(settings)
        return settings

    def save(self, settings: Settings) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as fh:
            json.dump(settings.to_dict(), fh, ensure_ascii=False, indent=2)

    @staticmethod
    def _ensure_work_dir(settings: Settings) -> None:
        path = resolve_work_dir(settings.work_dir)
        if not path.is_dir():
            path.mkdir(parents=True, exist_ok=True)
