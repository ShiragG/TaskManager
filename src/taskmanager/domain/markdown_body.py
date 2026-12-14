"""Markdown canon for Task Description, Comment, and Event text.

Stored text is markdown. Preview HTML is produced for Qt and is not written
back. Existing HTML is converted once when a database is opened. Event text
uses the same conversion and drops images.
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from urllib.parse import unquote

from markdown_it import MarkdownIt
from mdit_py_plugins.tasklists import tasklists_plugin

_HTML_MARKER_RE = re.compile(
    r"<(?:!DOCTYPE|html|body|p|br|div|span|b|strong|i|em|u|s|del|strike|"
    r"a|img|ul|ol|li|h[1-6]|table|blockquote|pre|code|hr)\b",
    re.IGNORECASE,
)
_TASK_LINE_RE = re.compile(
    r"^([ \t]*(?:[-+*]|\d+[.)])[ \t]+\[)([ xX])(\])",
    re.MULTILINE,
)
_CHECKBOX_INPUT_RE = re.compile(
    r"<input\b[^>]*\btask-list-item-checkbox\b[^>]*>",
    re.IGNORECASE,
)
_IMG_SRC_RE = re.compile(
    r'(<img\b[^>]*?\bsrc=")([^"]+)(")',
    re.IGNORECASE,
)
_ANCHOR_RE = re.compile(
    r'<a\s+href="([^"]*)"([^>]*)>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_RAW_HISTORY_IMG_RE = re.compile(r"<img\b[^>]*>?", re.IGNORECASE)
_RAW_HISTORY_SRC_RE = re.compile(
    r"""\bsrc\s*=\s*(['"])(.*?)\1""",
    re.IGNORECASE,
)
_MD_SPECIAL_RE = re.compile(r"([\\`*_\[]|])")
_MARKDOWN_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)\r\n]*\)")

_engine: MarkdownIt | None = None


def looks_like_html(text: str) -> bool:
    """True when text carries tags this app used to store as HTML."""
    return bool(text and _HTML_MARKER_RE.search(text))


def render_markdown(text: str) -> str:
    """GFM HTML: tables, strikethrough, task lists, and single-newline breaks."""
    if not text:
        return ""
    return _markdown_engine().render(text)


def markdown_to_plain(text: str) -> str:
    """Search/preview text: rendered markdown with markup removed."""
    if not text:
        return ""
    from taskmanager.domain import html_to_plain

    plain = html_to_plain(render_markdown(text)).replace("\ufffc", " ")
    return " ".join(plain.split())


def markdown_to_plain_with_urls(text: str) -> str:
    """Plain text plus link URLs that are not already visible."""
    if not text:
        return ""
    from taskmanager.domain import html_to_plain_with_urls

    plain = html_to_plain_with_urls(render_markdown(text)).replace("\ufffc", " ")
    return " ".join(plain.split())


def preview_html(text: str, *, images_dir: Path | None = None) -> str:
    """View-mode HTML. Checkboxes are links, not form controls.

    ``![](.images/name)`` is rewritten to a ``file:`` URL only in this HTML.
    """
    html = render_markdown(text)
    index = 0

    def checkbox(match: re.Match[str]) -> str:
        nonlocal index
        glyph = "☑" if "checked" in match.group(0).lower() else "☐"
        link = f'<a href="tm-task:{index}">{glyph}</a>'
        index += 1
        return link

    html = _CHECKBOX_INPUT_RE.sub(checkbox, html)
    if images_dir is not None:
        html = _rewrite_image_srcs(html, images_dir)
    return html


def render_history_html(
    rows: list[dict[str, str]], *, files_dir: Path | None = None
) -> str:
    """Read-only «История» HTML, in the order of ``rows``.

    Markdown images whose file is already in ``files_dir`` become local
    pictures. A link to a file in that folder becomes a local address.
    A missing file stays as its name. A leftover ``<img`` fragment
    is not shown as markup.
    """
    if not rows:
        return ""
    parts: list[str] = []
    for entry in rows:
        date_text = html.escape(str(entry.get("date") or ""))
        user = html.escape(str(entry.get("user_name") or ""))
        status = html.escape(str(entry.get("status_label") or ""))
        comment = str(entry.get("comment") or "")
        header = f"{date_text} — {user} — {status}"
        block = f"<p><b>{header}</b></p>"
        if comment:
            block += _history_comment_html(comment, files_dir)
        block += "<hr>"
        parts.append(block)
    return "".join(parts)


def _history_comment_html(comment: str, files_dir: Path | None) -> str:
    rendered = render_markdown(_history_comment_markdown(comment))
    rendered = _rewrite_history_images(rendered, files_dir)
    return _rewrite_history_file_links(rendered, files_dir)


def _history_comment_markdown(comment: str) -> str:
    """Turn a raw ``<img>`` (or a cut-off tag) into a file-name image link."""

    def repl(match: re.Match[str]) -> str:
        src_match = _RAW_HISTORY_SRC_RE.search(match.group(0))
        if src_match is None:
            return ""
        name = _history_image_name(src_match.group(2))
        if not name:
            return ""
        return f"\n\n![{name}]({name})\n\n"

    return _RAW_HISTORY_IMG_RE.sub(repl, comment)


def _history_image_name(src: str) -> str:
    raw = unquote(src).strip()
    if not raw or raw.lower().startswith(("data:", "javascript:")):
        return ""
    path = raw.split("?", 1)[0].split("#", 1)[0]
    if "://" in path:
        path = path.split("://", 1)[1]
        path = path.split("/", 1)[1] if "/" in path else ""
    name = path.replace("\\", "/").split("/")[-1].strip()
    if not name or name in {".", ".."} or any(ch in name for ch in '<>"\''):
        return ""
    return name


def _history_image_path(files_dir: Path, src: str) -> Path | None:
    raw = unquote(src).strip()
    if not raw or "://" in raw or raw.startswith("data:"):
        return None
    name = raw.replace("\\", "/").split("/")[-1]
    if not name or name in {".", ".."}:
        return None
    root = files_dir.resolve()
    path = (root / name).resolve()
    if path.parent != root:
        return None
    return path


def _rewrite_history_images(rendered: str, files_dir: Path | None) -> str:
    def repl(match: re.Match[str]) -> str:
        src = match.group(2)
        alt_match = re.search(r'\balt="([^"]*)"', match.group(0), re.IGNORECASE)
        visible = alt_match.group(1) if alt_match and alt_match.group(1) else ""
        if not visible:
            visible = html.escape(unquote(src).replace("\\", "/").split("/")[-1] or src)
        if files_dir is None:
            return visible
        path = _history_image_path(files_dir, src)
        if path is None or not path.is_file():
            return visible
        return f"{match.group(1)}{path.as_uri()}{match.group(3)}"

    return _IMG_SRC_RE.sub(repl, rendered)


def _history_file_href(href: str) -> str:
    """A comment-file name. An address with a scheme is left alone."""
    raw = html.unescape(unquote(href)).strip()
    if (
        not raw
        or "://" in raw
        or raw.startswith(("#", "/", "mailto:", "tm-task:", "data:"))
    ):
        return ""
    name = raw.replace("\\", "/").split("/")[-1].strip()
    if not name or name in {".", ".."}:
        return ""
    return name


def _rewrite_history_file_links(rendered: str, files_dir: Path | None) -> str:
    """A file that is already saved becomes a local address. Otherwise, its name."""

    def repl(match: re.Match[str]) -> str:
        href = match.group(1)
        if not _history_file_href(href):
            return match.group(0)
        label = re.sub(r"<[^>]+>", "", match.group(3)).strip()
        if not label:
            label = html.escape(_history_file_href(href))
        path = _history_image_path(files_dir, href) if files_dir is not None else None
        if path is None or not path.is_file():
            return label
        return f'<a href="{path.as_uri()}"{match.group(2)}>{match.group(3)}</a>'

    return _ANCHOR_RE.sub(repl, rendered)


def toggle_task(text: str, index: int) -> str:
    """Flip the ``index``-th ``- [ ]`` / ``- [x]`` marker. Unknown index is a no-op."""
    matches = list(_TASK_LINE_RE.finditer(text))
    if index < 0 or index >= len(matches):
        return text
    match = matches[index]
    mark = " " if match.group(2).lower() == "x" else "x"
    return text[: match.start(2)] + mark + text[match.end(2) :]


def strip_markdown_images(text: str) -> str:
    """Remove markdown image links. Other markup stays."""
    if not text:
        return text
    cleaned = _MARKDOWN_IMAGE_RE.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", cleaned)


def html_to_markdown(html: str, *, drop_images: bool = False) -> str:
    """Convert stored HTML once. Non-HTML is returned unchanged.

    Underline is dropped. ``file://`` images under ``.images/`` become
    ``![](.images/name)``. With ``drop_images``, those pictures are removed
    instead, including pictures already written as markdown image links.
    """
    if not looks_like_html(html):
        text = html
    else:
        from PySide6.QtGui import QTextDocument

        from taskmanager.domain import ensure_qt_app

        ensure_qt_app()
        doc = QTextDocument()
        doc.setHtml(html)
        text = document_to_markdown(doc, drop_images=drop_images)
    if drop_images:
        text = strip_markdown_images(text)
    return text


def document_to_markdown(doc, *, drop_images: bool = False) -> str:
    """Serialize a Qt document edited as rendered markdown."""
    from PySide6.QtGui import QTextCursor

    parts: list[str] = []
    prev_kind: str | None = None
    prev_style = None
    skip_until = -1
    code_lines: list[str] | None = None
    gap = False
    block = doc.begin()

    def flush_code() -> None:
        nonlocal code_lines, prev_kind, prev_style
        if not code_lines:
            code_lines = None
            return
        while code_lines and not code_lines[-1].strip():
            code_lines.pop()
        if code_lines:
            rendered = "```\n" + "\n".join(code_lines) + "\n```"
            _append_block(parts, "code", rendered, prev_kind, prev_style, None)
            prev_kind = "code"
            prev_style = None
        code_lines = None

    while block.isValid():
        if block.position() <= skip_until:
            block = block.next()
            continue
        cursor = QTextCursor(block)
        table = cursor.currentTable()
        if table is not None:
            flush_code()
            rendered = _table_markdown(table)
            if rendered:
                _append_block(parts, "table", rendered, prev_kind, prev_style, None)
                prev_kind = "table"
                prev_style = None
                gap = False
            last = table.cellAt(table.rows() - 1, table.columns() - 1)
            skip_until = last.lastPosition()
        elif _is_horizontal_rule(block):
            flush_code()
            rendered = _horizontal_rule_markdown(block)
            _append_block(parts, "hr", rendered, prev_kind, prev_style, None, gap=gap)
            prev_kind = "hr"
            prev_style = None
            gap = False
        elif _is_fenced_code_block(block):
            text = (
                block.text()
                .replace("\u2028", "\n")
                .replace("\u2029", "\n")
                .replace("\ufffc", "")
            )
            if code_lines is None:
                code_lines = []
            code_lines.extend(text.split("\n"))
        else:
            flush_code()
            kind, rendered, style = _block_markdown(
                block, drop_images=drop_images
            )
            if rendered:
                _append_block(
                    parts, kind, rendered, prev_kind, prev_style, style, gap=gap
                )
                prev_kind = kind
                prev_style = style
                gap = False
            else:
                gap = True
        block = block.next()
    flush_code()
    return "".join(parts).strip("\n")


def _append_block(
    parts: list[str],
    kind: str,
    rendered: str,
    prev_kind: str | None,
    prev_style,
    style,
    gap: bool = True,
) -> None:
    if parts:
        # Splitting a task row out of a bullet list makes two styles. They stay
        # on consecutive lines unless a blank block was really between them.
        # Other style changes keep the blank line Qt's HTML import does not.
        tight_list = kind == "list" and prev_kind == "list" and (
            style == prev_style or (_task_bullet_split(style, prev_style) and not gap)
        )
        parts.append("\n" if tight_list else "\n\n")
    parts.append(rendered)


def _task_bullet_split(style, prev_style) -> bool:
    return _is_markerless_style(style) != _is_markerless_style(prev_style)


def _is_markerless_style(style) -> bool:
    if style is None:
        return False
    from PySide6.QtGui import QTextListFormat

    return style == QTextListFormat.Style.ListStyleUndefined


def _markdown_engine() -> MarkdownIt:
    global _engine
    if _engine is None:
        engine = MarkdownIt("commonmark", {"breaks": True, "html": False})
        engine.enable("table")
        engine.enable("strikethrough")
        engine.use(tasklists_plugin)
        _engine = engine
    return _engine


def _rewrite_image_srcs(html: str, images_dir: Path) -> str:
    def repl(match: re.Match[str]) -> str:
        src = unquote(match.group(2))
        relative = src[2:] if src.startswith("./") else src
        if not relative.startswith(".images/"):
            return match.group(0)
        name = relative[len(".images/") :]
        if not name or name.startswith("/") or ".." in Path(name).parts:
            return match.group(0)
        path = (images_dir / name).resolve()
        return f"{match.group(1)}{path.as_uri()}{match.group(3)}"

    return _IMG_SRC_RE.sub(repl, html)


def _block_markdown(block, *, drop_images: bool = False) -> tuple[str, str, object]:
    from PySide6.QtGui import QTextListFormat

    text_list = block.textList()
    heading = block.blockFormat().headingLevel()
    task_mark = _leading_task_mark(block) if text_list is not None else None
    inline = _inline_markdown(
        block,
        skip_checkbox=task_mark is not None,
        ignore_bold=bool(heading),
        drop_images=drop_images,
    )
    if text_list is not None:
        fmt = text_list.format()
        style = fmt.style()
        indent = max(int(fmt.indent()) - 1, 0)
        if task_mark is not None:
            marker = f"- [{task_mark}] "
        elif style == QTextListFormat.Style.ListDecimal:
            marker = f"{text_list.itemNumber(block) + 1}. "
        else:
            marker = "- "
        body = inline.replace("\n", "\n" + "  " * indent + "  ")
        return "list", f"{'  ' * indent}{marker}{body}", style
    if not inline.strip():
        return "para", "", None
    if heading:
        return "heading", f"{'#' * heading} {inline}", None
    if block.blockFormat().leftMargin() >= 20:
        quoted = "\n".join(
            f"> {line}" if line else ">" for line in inline.split("\n")
        )
        return "quote", quoted, None
    return "para", inline, None


def _is_horizontal_rule(block) -> bool:
    """Qt stores a thematic break as an empty block with a trailing ruler."""
    from PySide6.QtGui import QTextFormat

    return block.blockFormat().hasProperty(
        QTextFormat.Property.BlockTrailingHorizontalRulerWidth
    )


def _horizontal_rule_markdown(block) -> str:
    if block.blockFormat().leftMargin() >= 20:
        return "> ---"
    return "---"


def _is_fenced_code_block(block) -> bool:
    """True for a ``<pre>`` line, not for inline ``code`` in a paragraph."""
    if block.textList() is not None:
        return False
    if block.blockFormat().headingLevel():
        return False
    if block.blockFormat().leftMargin() >= 20:
        return False
    return _is_mono(block.charFormat())


def _leading_task_mark(block) -> str | None:
    iterator = block.begin()
    while not iterator.atEnd():
        fragment = iterator.fragment()
        if fragment.isValid() and fragment.text().strip():
            return _task_mark(fragment.text())
        iterator += 1
    return None


def _task_mark(text: str) -> str | None:
    stripped = text.lstrip(" \t")
    if stripped.startswith("☑"):
        return "x"
    if stripped.startswith("☐"):
        return " "
    return None


def _inline_markdown(
    block,
    *,
    skip_checkbox: bool = False,
    ignore_bold: bool = False,
    drop_images: bool = False,
) -> str:
    pieces: list[str] = []
    skipping = skip_checkbox
    clip_at = _trailing_space_clip(block)
    iterator = block.begin()
    while not iterator.atEnd():
        fragment = iterator.fragment()
        if fragment.isValid():
            clipped = _clip_fragment_text(fragment, clip_at)
            if not clipped:
                iterator += 1
                continue
            text_override = None
            if skipping and clipped.strip():
                rest = _without_checkbox(clipped)
                skipping = False
                if not rest:
                    iterator += 1
                    continue
                if rest != fragment.text():
                    text_override = rest
            elif clipped != fragment.text():
                text_override = clipped
            piece = _fragment_markdown(
                fragment,
                ignore_bold=ignore_bold,
                text_override=text_override,
                drop_images=drop_images,
            )
            if piece:
                if (
                    pieces
                    and piece.startswith("![")
                    and not pieces[-1].endswith(("\n", " "))
                ):
                    pieces.append("\n")
                pieces.append(piece)
        iterator += 1
    text = "".join(pieces)
    if skip_checkbox and text.startswith(" "):
        text = text[1:]
    return text.rstrip(" ")


def _trailing_space_clip(block) -> int | None:
    """Qt stores a disposable trailing space on many blocks."""
    raw = block.text()
    if raw.endswith(" ") and not raw.endswith("  "):
        return block.position() + len(raw) - 1
    return None


def _clip_fragment_text(fragment, clip_at: int | None) -> str:
    text = fragment.text()
    if clip_at is None:
        return text
    start = fragment.position()
    end = start + len(text)
    if end <= clip_at:
        return text
    if start >= clip_at:
        return ""
    return text[: clip_at - start]


def _without_checkbox(text: str) -> str:
    if _task_mark(text) is None:
        return text
    return _drop_checkbox_prefix(text)


def _drop_checkbox_prefix(text: str) -> str:
    match = re.match(r"^[ \t]*[☐☑][ \t]?", text)
    if match is None:
        return text
    return text[match.end() :]


def _fragment_markdown(
    fragment,
    *,
    ignore_bold: bool = False,
    text_override: str | None = None,
    drop_images: bool = False,
) -> str:
    fmt = fragment.charFormat()
    if text_override is None and fmt.isImageFormat():
        if drop_images:
            return ""
        return _image_markdown(fmt.toImageFormat().name())
    if text_override is None:
        text = fragment.text()
    else:
        text = text_override
    text = text.replace("\u2028", "\n").replace("\u2029", "\n").replace("\ufffc", "")
    if not text:
        return ""
    if _is_mono(fmt):
        return _wrap_code(text)
    href = fmt.anchorHref() if fmt.isAnchor() else ""
    if href.startswith("tm-task:"):
        href = ""
    from PySide6.QtGui import QFont

    bold = (not ignore_bold) and fmt.fontWeight() >= int(QFont.Weight.Bold)
    italic = fmt.fontItalic()
    strike = fmt.fontStrikeOut()
    return _wrap_styled(text, bold=bold, italic=italic, strike=strike, href=href)


def _wrap_styled(
    text: str,
    *,
    bold: bool,
    italic: bool,
    strike: bool,
    href: str,
) -> str:
    lines = [_escape_inline(line) for line in text.split("\n")]
    wrapped: list[str] = []
    for line in lines:
        if not line:
            wrapped.append("")
            continue
        body = line
        if strike:
            body = f"~~{body}~~"
        if bold and italic:
            body = f"***{body}***"
        elif bold:
            body = f"**{body}**"
        elif italic:
            body = f"*{body}*"
        if href:
            body = f"[{body}]({href})"
        wrapped.append(body)
    return "\n".join(wrapped)


def _wrap_code(text: str) -> str:
    if "\n" in text or "`" in text:
        fence = "```"
        while fence in text:
            fence += "`"
        return f"{fence}\n{text}\n{fence}"
    return f"`{text}`"


def _escape_inline(text: str) -> str:
    return _MD_SPECIAL_RE.sub(r"\\\1", text)


def _is_mono(fmt) -> bool:
    family = fmt.font().family().casefold()
    return "mono" in family or fmt.fontFixedPitch()


def _image_markdown(src: str) -> str:
    relative = _images_relative(src)
    if relative:
        return f"![]({relative})"
    if not src:
        return ""
    return f"![]({src})"


def _images_relative(src: str) -> str | None:
    if not src or src.lower().startswith("data:"):
        return None
    path_str = src
    if src.lower().startswith("file:"):
        try:
            path_str = str(Path.from_uri(src))
        except (ValueError, OSError):
            return None
    normalized = path_str.replace("\\", "/")
    marker = "/.images/"
    index = normalized.lower().find(marker)
    if index >= 0:
        return normalized[index + 1 :]
    if normalized.lower().startswith(".images/"):
        return normalized
    return None


def _table_markdown(table) -> str:
    from PySide6.QtGui import QTextCursor

    rows: list[str] = []
    for row_index in range(table.rows()):
        cells: list[str] = []
        for column in range(table.columns()):
            cell = table.cellAt(row_index, column)
            cursor = cell.firstCursorPosition()
            cursor.setPosition(cell.lastPosition(), QTextCursor.MoveMode.KeepAnchor)
            text = cursor.selectedText().replace("\u2029", " ").replace("\u2028", " ")
            text = text.replace("|", "\\|").strip() or " "
            cells.append(text)
        rows.append("| " + " | ".join(cells) + " |")
    if not rows:
        return ""
    separator = "| " + " | ".join("---" for _ in range(table.columns())) + " |"
    return "\n".join([rows[0], separator, *rows[1:]])
