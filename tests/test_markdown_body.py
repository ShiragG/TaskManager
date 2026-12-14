import os
import subprocess
import sys
from pathlib import Path

from taskmanager.domain.markdown_body import (
    html_to_markdown,
    looks_like_html,
    markdown_to_plain,
    markdown_to_plain_with_urls,
    preview_html,
    render_history_html,
    render_markdown,
    toggle_task,
)


def test_render_gfm_breaks_table_strike_and_task_list():
    html = render_markdown(
        "one\ntwo\n\n~~no~~\n\n- [ ] open\n- [x] shut\n\n| a | b |\n| --- | --- |\n| 1 | 2 |"
    )
    assert "<br" in html
    assert "<s>no</s>" in html
    assert 'type="checkbox"' in html
    assert "<table>" in html
    assert "<td>1</td>" in html


def test_plain_strips_markup_and_keeps_link_url():
    assert markdown_to_plain("**visible** word") == "visible word"
    assert (
        markdown_to_plain_with_urls("[Hello](https://example.com)")
        == "Hello https://example.com"
    )


def test_preview_checkbox_is_a_link_and_image_src_is_local():
    images = Path("/tmp/task/.images")
    html = preview_html("- [ ] todo\n\n![](.images/shot.png)", images_dir=images)
    assert "<input" not in html
    assert 'href="tm-task:0"' in html
    assert "☐" in html
    uri = images.joinpath("shot.png").resolve().as_uri()
    assert f'src="{uri}"' in html
    assert 'src=".images/shot.png"' not in html


def test_toggle_task_flips_nth_marker():
    source = "- [ ] one\n- [x] two\n- [ ] three"
    once = toggle_task(source, 0)
    assert once.splitlines()[0] == "- [x] one"
    assert once.splitlines()[1] == "- [x] two"
    back = toggle_task(once, 1)
    assert back.splitlines()[1] == "- [ ] two"
    assert toggle_task(source, 9) == source


def test_html_migration_keeps_markdown_formatting_and_drops_underline():
    html = (
        "<p>Hello <b>bold</b> <i>it</i> <u>under</u></p>"
        "<p>line<br>next</p>"
        '<p><a href="https://example.com">Hello</a></p>'
    )
    markdown = html_to_markdown(html)
    assert "**bold**" in markdown
    assert "*it*" in markdown
    assert "under" in markdown
    assert "<u>" not in markdown
    assert "line\nnext" in markdown
    assert "[Hello](https://example.com)" in markdown
    assert markdown_to_plain(markdown) == "Hello bold it under line next Hello"


def test_html_image_under_images_dir_becomes_relative_link():
    uri = Path("/tmp/task/.images/hash.png").resolve().as_uri()
    html = f'<p>see</p><a href="{uri}"><img src="{uri}"></a>'
    markdown = html_to_markdown(html)
    assert markdown.startswith("see")
    assert "![](.images/hash.png)" in markdown
    assert "file:" not in markdown
    assert "<img" not in markdown


def test_preview_round_trip_keeps_text_formatting(qapp):
    samples = (
        "**жирный** и *курсив* и ~~нет~~ и `код`",
        "**жирный**\n\n- [ ] дело",
        "# Заголовок",
        "## Второй",
        "# *курсив*",
        "> цитата с **жирным**",
        "- один\n- два\n\n1. a\n2. b",
        "- [ ] дело\n- [x] готово",
        "- [ ] a\n  - [x] nested",
        "```\nline1\nline2\n```",
        "`inline`",
        "[ссылка](https://example.com)",
        "строка\nещё",
        "| a | b |\n| --- | --- |\n| 1 | 2 |",
        "---",
        "before\n\n---\n\nafter",
        "> ---",
        "```\n---\n```",
    )
    for source in samples:
        assert html_to_markdown(preview_html(source)) == source


def test_horizontal_rule_round_trips_and_other_markers_become_dashes(qapp):
    assert html_to_markdown(preview_html("---")) == "---"
    assert html_to_markdown(preview_html("***")) == "---"
    assert html_to_markdown(preview_html("___")) == "---"
    assert html_to_markdown(preview_html("before\n\n---\n\nafter")) == (
        "before\n\n---\n\nafter"
    )
    assert html_to_markdown("<p>a</p><hr /><p>b</p>") == "a\n\n---\n\nb"
    assert html_to_markdown(preview_html("Title\n---\n")) == "## Title"
    migrated = html_to_markdown("<p><u>under</u></p><hr>")
    assert "<u>" not in migrated
    assert migrated == "under\n\n---"


def test_html_round_trip_does_not_crash_without_a_qt_app():
    """setHtml segfaults the process when pytest did not create QApplication."""
    script = (
        "from taskmanager.domain.markdown_body import html_to_markdown, preview_html\n"
        "source = '**жирный** и *курсив* и `код`'\n"
        "assert html_to_markdown(preview_html(source)) == source\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr


def test_plain_text_is_not_treated_as_html():
    assert looks_like_html("hello") is False
    assert html_to_markdown("**already**") == "**already**"
    assert html_to_markdown("see <file>") == "see <file>"


def test_drop_images_keeps_text_and_removes_pictures():
    import base64

    from taskmanager.domain.markdown_body import strip_markdown_images

    png = base64.b64encode(
        bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
            "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082"
        )
    ).decode()
    html = (
        "<p>see <b>bold</b> <u>under</u></p>"
        f'<p><img src="data:image/png;base64,{png}"></p>'
        "<p>after</p>"
    )
    markdown = html_to_markdown(html, drop_images=True)
    assert "**bold**" in markdown
    assert "under" in markdown
    assert "see" in markdown
    assert "after" in markdown
    assert "<u>" not in markdown
    assert "![](" not in markdown
    assert "data:image" not in markdown
    kept = html_to_markdown(html)
    assert "![](" in kept
    assert "data:image" in kept

    uri = Path("/tmp/task/.images/hash.png").resolve().as_uri()
    linked = f'<p>see</p><a href="{uri}"><img src="{uri}"></a><p>tail</p>'
    without = html_to_markdown(linked, drop_images=True)
    assert "see" in without
    assert "tail" in without
    assert "![](" not in without
    assert "file:" not in without

    plain = html_to_markdown("**keep** ![](pic.png)\n\nstay", drop_images=True)
    assert plain == "**keep** \n\nstay"
    assert strip_markdown_images("see ![](a.png) tail") == "see  tail"


def test_history_html_shows_a_saved_picture_and_a_missing_name(tmp_path: Path):
    rows = [
        {
            "date": "2",
            "user_name": "Новый",
            "status_label": "",
            "comment": "текст\n\n![shot.png](shot.png)",
        }
    ]
    missing = render_history_html(rows, files_dir=tmp_path)
    assert "shot.png" in missing
    assert "<img" not in missing
    (tmp_path / "shot.png").write_bytes(b"png")
    shown = render_history_html(rows, files_dir=tmp_path)
    assert (tmp_path / "shot.png").resolve().as_uri() in shown
    assert "Новый" in shown


def test_history_html_links_a_saved_file_and_shows_a_missing_name(tmp_path: Path):
    rows = [
        {
            "date": "1",
            "user_name": "А",
            "status_label": "",
            "comment": (
                "смотри\n\n[note.txt](note.txt)\n\n[gone.txt](gone.txt)\n\n"
                "[сайт](https://example.com/a)"
            ),
        }
    ]
    missing = render_history_html(rows, files_dir=tmp_path)
    assert "note.txt" in missing
    assert "gone.txt" in missing
    assert 'href="note.txt"' not in missing
    assert 'href="gone.txt"' not in missing
    assert "https://example.com/a" in missing
    (tmp_path / "note.txt").write_text("hi", encoding="utf-8")
    shown = render_history_html(rows, files_dir=tmp_path)
    assert (tmp_path / "note.txt").resolve().as_uri() in shown
    assert "gone.txt" in shown
    assert 'href="gone.txt"' not in shown
    assert "https://example.com/a" in shown


def test_history_html_hides_a_raw_img_fragment(tmp_path: Path):
    rows = [
        {
            "date": "1",
            "user_name": "А",
            "status_label": "",
            "comment": (
                'смотри <img src="https://static.okdesk.ru/shot.png?token=x"> '
                "хвост <img"
            ),
        }
    ]
    missing = render_history_html(rows, files_dir=tmp_path)
    assert "<img" not in missing
    assert "&lt;img" not in missing
    assert "shot.png" in missing
    assert "смотри" in missing
    assert "хвост" in missing
    (tmp_path / "shot.png").write_bytes(b"png")
    shown = render_history_html(rows, files_dir=tmp_path)
    assert (tmp_path / "shot.png").resolve().as_uri() in shown
    assert "token=" not in shown
    assert "хвост" in shown
