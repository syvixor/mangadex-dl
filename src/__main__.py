import os
import re
import sys
import time
import shutil
import zipfile
import threading
import requests
import questionary
from tqdm import tqdm
from prompt_toolkit import Application
from prompt_toolkit.application.current import get_app
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import FormattedTextControl, Layout, Window
from prompt_toolkit.styles import Style

try:
    from . import __version__
except ImportError:
    __version__ = "0.2.0"

# ╔══════════════════════════════════════════════════════════════╗
# ║                      GLOBAL CONSTANTS                        ║
# ╚══════════════════════════════════════════════════════════════╝

MANGADEX_API = "https://api.mangadex.org"

LANGS_MAP = {
    "ar": "Arabic",
    "bg": "Bulgarian",
    "de": "German",
    "en": "English",
    "es": "Spanish",
    "es-la": "Spanish (Latin America)",
    "fr": "French",
    "id": "Indonesian",
    "it": "Italian",
    "ko": "Korean",
    "nl": "Dutch",
    "pl": "Polish",
    "pt": "Portuguese (Portugal)",
    "pt-br": "Portuguese (Brazil)",
    "ru": "Russian",
    "tr": "Turkish",
    "uk": "Ukrainian",
    "vi": "Vietnamese",
    "zh": "Chinese"
}

SUPPORTED_LANGS = list(LANGS_MAP.keys())
MODE_CHOICES = ["Solo", "Bulk"]
FORMAT_CHOICES = ["ZIP", "CBZ"]
NSFW_CHOICES = ["Yes", "No"]

# ╔══════════════════════════════════════════════════════════════╗
# ║                     UTILITY / HELPERS                        ║
# ╚══════════════════════════════════════════════════════════════╝

def safe_filename(name: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "_", name)


def is_chapter_number(val: str) -> bool:
    return bool(re.match(r'^\d+(\.\d+)?$', str(val)))


def check_api_error(resp_json, context="Request", verbose=True):
    if resp_json.get("result") == "error":
        err = resp_json.get("errors", [{}])[0]
        if verbose:
            print(f"✗ {context} Failed: {err.get('title', 'Unknown Error...')} - {err.get('detail', 'No Detail...')}")
        return True
    return False

# ╔══════════════════════════════════════════════════════════════╗
# ║                    CHAPTER DOWNLOADING                       ║
# ╚══════════════════════════════════════════════════════════════╝

def chapter_download(chapter_id: str, zip_filename: str = None, chapter_num: str = None,
                     lang_code: str = None, archive_format: str = "zip",
                     progress_callback=None):
    if progress_callback is not None:
        progress_callback("metadata", 0, 0, "")

    if chapter_num is None or lang_code is None:
        meta_url = f"{MANGADEX_API}/chapter/{chapter_id}"
        meta = requests.get(meta_url).json()
        if check_api_error(meta, "Fetch Chapter Metadata", verbose=progress_callback is None):
            if progress_callback is not None:
                err = meta.get("errors", [{}])[0]
                raise RuntimeError(
                    f"Fetch Chapter Metadata Failed: "
                    f"{err.get('title', 'Unknown Error...')} - "
                    f"{err.get('detail', 'No Detail...')}"
                )
            return None
        attrs = meta["data"]["attributes"]
        chapter_num = attrs.get("chapter") or attrs.get("title") or "Untitled"
        lang_code = attrs.get("translatedLanguage", "xx")

    # Fetch server details for downloading images
    url = f"{MANGADEX_API}/at-home/server/{chapter_id}"
    r = requests.get(url)
    r.raise_for_status()
    data = r.json()

    base_url = data["baseUrl"]
    hash_code = data["chapter"]["hash"]
    pages = data["chapter"]["data"]
    quality = "data"

    if progress_callback is not None:
        progress_callback("server", 0, 0, str(chapter_num))

    if zip_filename is None:
        safe_name = safe_filename(str(chapter_num))
        if is_chapter_number(chapter_num):
            zip_filename = f"chapter-{chapter_num}-{lang_code}.{archive_format}"
        else:
            zip_filename = f"{safe_name}-{lang_code}.{archive_format}"

    with zipfile.ZipFile(zip_filename, "w") as zipf:
        if progress_callback is not None:
            progress_callback("pages", 0, len(pages), str(chapter_num))
            page_iter = enumerate(pages, 1)
        else:
            page_iter = enumerate(
                tqdm(pages, desc=f"✦ Processing {chapter_num}",
                     bar_format="{l_bar}{bar} {n_fmt}/{total_fmt}"), 1
            )
        for i, page in page_iter:
            img_url = f"{base_url}/{quality}/{hash_code}/{page}"
            img_data = requests.get(img_url).content

            ext = os.path.splitext(page)[1]
            short_name = f"{i:03d}{ext}"
            zipf.writestr(short_name, img_data)
            if progress_callback is not None:
                progress_callback("pages", i, len(pages), str(chapter_num))

    if progress_callback is None:
        print(f"✓ Downloaded & Saved as {zip_filename}")
    else:
        progress_callback("saved", len(pages), len(pages), zip_filename)
    return zip_filename

# ╔══════════════════════════════════════════════════════════════╗
# ║                    BULK MANGA DOWNLOAD                       ║
# ╚══════════════════════════════════════════════════════════════╝

def fetch_manga_chapters(manga_id, selected_langs, include_nsfw):
    lang_params = "&".join([f"translatedLanguage[]={lang}" for lang in selected_langs])

    if include_nsfw:
        ratings = "&".join([
            "contentRating[]=safe",
            "contentRating[]=suggestive",
            "contentRating[]=erotica",
            "contentRating[]=pornographic"
        ])
    else:
        ratings = "&".join([
            "contentRating[]=safe",
            "contentRating[]=suggestive"
        ])

    url = (f"{MANGADEX_API}/manga/{manga_id}/feed?"
           f"limit=500&order[chapter]=asc&includeExternalUrl=0&{lang_params}&{ratings}")

    r = requests.get(url)
    r.raise_for_status()
    feed = r.json()["data"]

    chapters = []
    chapter_map = {}
    chapter_nums = {}
    chapter_langs = {}

    for ch in feed:
        ch_id = ch["id"]
        attrs = ch["attributes"]
        ch_number = attrs.get("chapter")
        lang_code = attrs.get("translatedLanguage")
        language = LANGS_MAP.get(lang_code, lang_code)
        title = attrs.get("title") or "Oneshot"

        if ch_number:
            display_name = f"Chapter {ch_number} [{language}]"
        else:
            display_name = f"{title} [{language}]"

        chapters.append(display_name)
        chapter_map[display_name] = ch_id
        chapter_nums[ch_id] = ch_number or title
        chapter_langs[ch_id] = lang_code

    return chapters, chapter_map, chapter_nums, chapter_langs


def bulk_download(manga_id: str, archive_format: str = "zip"):
    selected_langs = questionary.checkbox(
        "Select Languages:",
        choices=[f"{code} - {LANGS_MAP[code]}" for code in SUPPORTED_LANGS]
    ).ask()

    if not selected_langs:
        print("✗ No Languages Selected...")
        return

    selected_langs = [choice.split(" - ")[0] for choice in selected_langs]
    include_nsfw = questionary.confirm("Include NSFW?", default=False).ask()

    chapters, chapter_map, chapter_nums, chapter_langs = fetch_manga_chapters(
        manga_id, selected_langs, include_nsfw
    )

    if not chapters:
        print("✗ No Chapters Found For Selected Language(s)...")
        return

    selected = questionary.checkbox(
        "Select Chapters To Download:",
        choices=chapters
    ).ask()

    if not selected:
        print("✗ No Chapters Selected...")
        return

    os.makedirs(manga_id, exist_ok=True)

    for sel in selected:
        chap_id = chapter_map[sel]
        chap_num = chapter_nums[chap_id]
        chap_lang = chapter_langs[chap_id]

        if is_chapter_number(chap_num):
            zip_filename = os.path.join(manga_id, f"chapter-{chap_num}-{chap_lang}.{archive_format}")
        else:
            zip_filename = os.path.join(manga_id, f"{safe_filename(str(chap_num))}-{chap_lang}.{archive_format}")

        zip_filename = zip_filename.lower()
        chapter_download(chap_id, zip_filename, chap_num, chap_lang, archive_format)

# ╔══════════════════════════════════════════════════════════════╗
# ║                        TUI / STYLING                         ║
# ╚══════════════════════════════════════════════════════════════╝

TUI_STYLE = Style.from_dict({
    "title": "bold #7dd3fc",
    "separator": "#4b5563",
    "heading": "bold #a5b4fc",
    "provider": "#d1d5db",
    "selected": "bold reverse #ffffff",
    "muted": "#9ca3af",
    "value": "#e5e7eb",
    "label": "bold #e5e7eb",
    "input": "bold #facc15",
    "input-border": "#6b7280",
    "hint": "#9ca3af",
    "success": "bold #4ade80",
    "error": "bold #f87171",
    "progress": "#38bdf8",
})


def _truncate(text, width):
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return "…"
    return text[:width - 1] + "…"


def run_legacy():
    print("✦ Mangadex Downloader ✦")
    while True:
        mode = questionary.select(
            "Choose Mode:",
            choices=["Solo", "Bulk"]
        ).ask()

        archive_format = questionary.select(
            "Select Archive Format:",
            choices=["ZIP", "CBZ"]
        ).ask()
        archive_format = archive_format.lower()

        if mode == "Solo":
            chap_id = questionary.text("Enter Chapter ID:").ask()
            chapter_download(chap_id, archive_format=archive_format)
        else:
            manga_id = questionary.text("Enter Manga ID:").ask()
            bulk_download(manga_id, archive_format=archive_format)

        again = questionary.confirm("Continue?", default=True).ask()
        if not again:
            print("✦ Goodbye!")
            break


def run_tui():
    state = {
        "stage": "mode",
        "mode_index": 0,
        "format_index": 0,
        "selected_mode": None,
        "selected_format": None,
        "input_value": "",
        "chapter_id": "",
        "manga_id": "",
        "selected_langs": set(),
        "lang_cursor": 0,
        "lang_scroll": 0,
        "nsfw_index": 1,
        "chapter_items": [],
        "chapter_selected": set(),
        "chapter_cursor": 0,
        "chapter_scroll": 0,
        "form_error": "",
        "error": "",
        "progress_stage": "",
        "progress_current": 0,
        "progress_total": 0,
        "progress_label": "",
        "chapter_index": 0,
        "chapter_total": 0,
        "saved_paths": [],
        "continue_choice": 0,
    }
    spinner_frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]

    def get_terminal_size():
        try:
            size = get_app().output.get_size()
            return max(20, size.columns - 1), max(12, size.rows)
        except Exception:
            size = shutil.get_terminal_size((80, 24))
            return max(20, size.columns - 1), max(12, size.lines)

    def list_visible_rows(total):
        if total <= 0:
            return 1
        _, height = get_terminal_size()
        return max(1, min(total, max(3, height - 10)))

    def ensure_scroll(prefix, total):
        cursor = state[prefix + "_cursor"]
        visible = list_visible_rows(total)
        scroll = state[prefix + "_scroll"]
        if cursor < scroll:
            scroll = cursor
        elif cursor >= scroll + visible:
            scroll = cursor - visible + 1
        scroll = max(0, min(scroll, max(0, total - visible)))
        state[prefix + "_scroll"] = scroll

    def move_list(prefix, delta, total, event):
        state[prefix + "_cursor"] = (state[prefix + "_cursor"] + delta) % total
        state["form_error"] = ""
        ensure_scroll(prefix, total)
        event.app.invalidate()

    def reset_all(event=None):
        state.update({
            "stage": "mode",
            "mode_index": 0,
            "format_index": 0,
            "selected_mode": None,
            "selected_format": None,
            "input_value": "",
            "chapter_id": "",
            "manga_id": "",
            "selected_langs": set(),
            "lang_cursor": 0,
            "lang_scroll": 0,
            "nsfw_index": 1,
            "chapter_items": [],
            "chapter_selected": set(),
            "chapter_cursor": 0,
            "chapter_scroll": 0,
            "form_error": "",
            "error": "",
            "progress_stage": "",
            "progress_current": 0,
            "progress_total": 0,
            "progress_label": "",
            "chapter_index": 0,
            "chapter_total": 0,
            "saved_paths": [],
            "continue_choice": 0,
        })
        if event is not None:
            event.app.invalidate()

    def render():
        content_width, _ = get_terminal_size()
        stage = state["stage"]
        out = []

        def add_parts(parts, max_width=None):
            remaining = content_width if max_width is None else max_width
            for style, text in parts:
                if remaining <= 0:
                    break
                text = _truncate(text, remaining)
                if text:
                    out.append((style, text))
                    remaining -= len(text)
            out.append(("", "\n"))

        def add_line(style, text=""):
            add_parts([(style, text)])

        def add_selectable(text, selected):
            if selected:
                text = text + " " * max(0, content_width - len(text) - 1)
            add_line("class:selected" if selected else "class:provider", " " + text)

        add_line("class:title", f" ✦ Mangadex Downloader v{__version__}")
        add_line("class:separator", "─" * content_width)

        mode_display = state["selected_mode"] or MODE_CHOICES[state["mode_index"]]
        format_display = (
            state["selected_format"].upper()
            if state["selected_format"]
            else FORMAT_CHOICES[state["format_index"]]
        )
        add_parts([
            ("class:label", " Mode: "),
            ("class:value", mode_display),
            ("class:muted", "    "),
            ("class:label", "Format: "),
            ("class:value", format_display),
        ])
        add_line("class:separator", "─" * content_width)

        if stage == "mode":
            add_line("class:heading", " Choose Mode:")
            for idx, option in enumerate(MODE_CHOICES):
                selected = idx == state["mode_index"]
                add_selectable(("▸ " if selected else "  ") + option, selected)
            add_line("")
            desc = (
                "Solo — download a single chapter by chapter ID."
                if state["mode_index"] == 0
                else "Bulk — download chapters from a manga ID."
            )
            add_line("class:hint", " " + desc)
            add_line("class:hint", " Use ↑/↓ and press Enter to select a mode.")

        elif stage == "format":
            add_line("class:heading", " Select Archive Format:")
            for idx, option in enumerate(FORMAT_CHOICES):
                selected = idx == state["format_index"]
                add_selectable(("▸ " if selected else "  ") + option, selected)
            add_line("")
            add_line("class:hint", " ZIP — standard ZIP archive.")
            add_line("class:hint", " CBZ — ZIP archive with a .cbz extension.")

        elif stage == "input":
            is_solo = state["selected_mode"] == "Solo"
            add_line("class:heading", " Enter Chapter ID:" if is_solo else " Enter Manga ID:")
            value = state["input_value"]
            add_parts([
                ("class:label", "  "),
                ("class:input-border", "["),
                ("class:input", (value + "█") if value else "█"),
                ("class:input-border", "]"),
            ])
            add_line("class:hint", "  Type or paste the UUID, then press Enter.")
            if state["form_error"]:
                add_parts([
                    ("class:label", " Status: "),
                    ("class:error", f"✗ {state['form_error']}"),
                ])

        elif stage == "languages":
            total = len(SUPPORTED_LANGS)
            visible = list_visible_rows(total)
            ensure_scroll("lang", total)
            scroll = state["lang_scroll"]
            end = min(total, scroll + visible)
            left = " Select Languages:"
            right = f"{scroll + 1}-{end} of {total} "
            padding = max(1, content_width - len(left) - len(right))
            add_parts([
                ("class:heading", left),
                ("", " " * padding),
                ("class:muted", right),
            ])
            for idx in range(scroll, end):
                code = SUPPORTED_LANGS[idx]
                selected = code in state["selected_langs"]
                cursor = idx == state["lang_cursor"]
                box = "[✓] " if selected else "[ ] "
                text = ("▸ " if cursor else "  ") + box + f"{code} - {LANGS_MAP[code]}"
                text = _truncate(text, content_width - 1)
                text = text + " " * max(0, content_width - len(text) - 1)
                if cursor:
                    style = "class:selected"
                elif selected:
                    style = "class:success"
                else:
                    style = "class:provider"
                add_line(style, " " + text)
            if state["form_error"]:
                add_parts([
                    ("class:label", " Status: "),
                    ("class:error", f"✗ {state['form_error']}"),
                ])
            else:
                add_parts([
                    ("class:label", " Status: "),
                    ("class:value", f"{len(state['selected_langs'])} language(s) selected."),
                ])

        elif stage == "nsfw":
            add_line("class:heading", " Include NSFW?")
            yes_selected = state["nsfw_index"] == 0
            no_selected = state["nsfw_index"] == 1
            add_parts([
                ("class:label", "  "),
                ("class:selected" if yes_selected else "class:provider", " Yes "),
                ("", "   "),
                ("class:selected" if no_selected else "class:provider", " No "),
            ])
            add_line("")
            add_line("class:hint", " Yes includes safe, suggestive, erotica and pornographic ratings.")
            add_line("class:hint", " No includes safe and suggestive ratings only (default).")

        elif stage == "fetching":
            frame = spinner_frames[int(time.monotonic() * 10) % len(spinner_frames)]
            add_line("class:heading", f" {frame} Fetching Chapter List...")
            add_line("class:muted", " Requesting chapters from Mangadex...")
            langs = ", ".join(code for code in SUPPORTED_LANGS if code in state["selected_langs"])
            add_line("class:muted", f" Languages: {langs}")
            include_nsfw = state["nsfw_index"] == 0
            add_line("class:muted", f" Include NSFW: {'Yes' if include_nsfw else 'No'}")

        elif stage == "chapters":
            items = state["chapter_items"]
            total = len(items)
            visible = list_visible_rows(total)
            ensure_scroll("chapter", total)
            scroll = state["chapter_scroll"]
            end = min(total, scroll + visible)
            left = " Select Chapters To Download:"
            right = f"{scroll + 1}-{end} of {total} "
            padding = max(1, content_width - len(left) - len(right))
            add_parts([
                ("class:heading", left),
                ("", " " * padding),
                ("class:muted", right),
            ])
            for idx in range(scroll, end):
                item = items[idx]
                selected = idx in state["chapter_selected"]
                cursor = idx == state["chapter_cursor"]
                box = "[✓] " if selected else "[ ] "
                text = ("▸ " if cursor else "  ") + box + item["display"]
                text = _truncate(text, content_width - 1)
                text = text + " " * max(0, content_width - len(text) - 1)
                if cursor:
                    style = "class:selected"
                elif selected:
                    style = "class:success"
                else:
                    style = "class:provider"
                add_line(style, " " + text)
            if state["form_error"]:
                add_parts([
                    ("class:label", " Status: "),
                    ("class:error", f"✗ {state['form_error']}"),
                ])
            else:
                add_parts([
                    ("class:label", " Status: "),
                    ("class:value", f"{len(state['chapter_selected'])} chapter(s) selected."),
                ])

        elif stage == "downloading":
            frame = spinner_frames[int(time.monotonic() * 10) % len(spinner_frames)]
            progress_stage = state["progress_stage"]
            chapter_prefix = ""
            if state["chapter_total"] > 1:
                chapter_prefix = f"[{state['chapter_index']}/{state['chapter_total']}] "

            if progress_stage == "pages" and state["progress_total"] > 0:
                total = state["progress_total"]
                current = state["progress_current"]
                percent = min(100, int(current * 100 / total))
                label = state["progress_label"]
                add_parts([
                    ("class:label", " Status: "),
                    ("class:progress",
                     f"{frame} {chapter_prefix}Downloading {label} — page {current}/{total}..."),
                ])
                bar_width = max(10, min(40, content_width - 16))
                filled = int(bar_width * current / total)
                bar = "█" * filled + "░" * (bar_width - filled)
                add_parts([
                    ("", " "),
                    ("class:progress", bar),
                    ("class:value", f" {percent}%"),
                ])
            elif progress_stage == "saved":
                add_parts([
                    ("class:label", " Status: "),
                    ("class:progress", f"{frame} {chapter_prefix}Saving archive..."),
                ])
                add_line("")
            else:
                label = state["progress_label"]
                suffix = f" ({label})" if label else ""
                add_parts([
                    ("class:label", " Status: "),
                    ("class:progress", f"{frame} {chapter_prefix}Fetching chapter metadata{suffix}..."),
                ])
                add_line("")

        elif stage == "done":
            add_parts([
                ("class:label", " Status: "),
                ("class:success", "✓ Download Complete"),
            ])
            saved = state["saved_paths"]
            if len(saved) == 1:
                saved_text = saved[0]
            elif len(saved) > 1:
                saved_text = f"{len(saved)} file(s) saved in {state['manga_id']}/"
            else:
                saved_text = "(unknown)"
            add_parts([
                ("class:label", " Saved:  "),
                ("class:value", saved_text),
            ])
            yes_selected = state["continue_choice"] == 0
            add_parts([
                ("class:label", " Continue?  "),
                ("class:selected" if yes_selected else "class:provider", " Yes "),
                ("", "   "),
                ("class:selected" if not yes_selected else "class:provider", " No "),
            ])

        else:
            add_parts([
                ("class:label", " Status: "),
                ("class:error", "✗ Error"),
            ])
            add_line("class:error", f"  {state['error'] or 'Unknown error'}")
            add_line("class:hint", " Press Enter or Esc to return to mode selection.")

        add_line("class:separator", "─" * content_width)
        if stage in ("mode", "format"):
            footer = " ↑/↓ select · Enter confirm · Esc quit/back · Ctrl+C quit"
        elif stage == "input":
            footer = " Type ID · Backspace delete · Enter confirm · Esc back · Ctrl+C quit"
        elif stage in ("languages", "chapters"):
            footer = " ↑/↓ move · Space toggle · Enter confirm · Esc back · Ctrl+C quit"
        elif stage == "nsfw":
            footer = " ←/→ or h/l choose Yes/No · Enter confirm · Esc back · Ctrl+C quit"
        elif stage in ("fetching", "downloading"):
            footer = " Working... · Ctrl+C quit"
        elif stage == "done":
            footer = " ←/→ or h/l choose Yes/No · Enter confirm · Esc exit"
        else:
            footer = " Enter/Esc back to mode selection · Ctrl+C quit"
        add_line("class:hint", footer)
        return out

    kb = KeyBindings()

    def start_solo_download(event):
        chapter_id = state["chapter_id"]
        archive_format = state["selected_format"]
        state["stage"] = "downloading"
        state["progress_stage"] = "metadata"
        state["progress_current"] = 0
        state["progress_total"] = 0
        state["progress_label"] = ""
        state["chapter_index"] = 1
        state["chapter_total"] = 1
        state["saved_paths"] = []
        state["error"] = ""
        state["form_error"] = ""
        event.app.invalidate()

        def on_progress(progress_stage, current, total, label=""):
            state["progress_stage"] = progress_stage
            state["progress_current"] = current
            state["progress_total"] = total
            if label:
                state["progress_label"] = label
            app.invalidate()

        def worker():
            try:
                saved = chapter_download(
                    chapter_id,
                    archive_format=archive_format,
                    progress_callback=on_progress
                )
                state["saved_paths"] = [saved] if saved else []
                state["stage"] = "done"
                state["continue_choice"] = 0
            except Exception as e:
                state["error"] = str(e)
                state["stage"] = "error"
            finally:
                app.invalidate()

        threading.Thread(target=worker, daemon=True).start()

    def start_fetch_chapters(event):
        manga_id = state["manga_id"]
        selected_langs = [code for code in SUPPORTED_LANGS if code in state["selected_langs"]]
        include_nsfw = state["nsfw_index"] == 0
        state["stage"] = "fetching"
        state["form_error"] = ""
        state["error"] = ""
        event.app.invalidate()

        def worker():
            try:
                chapters, chapter_map, chapter_nums, chapter_langs = fetch_manga_chapters(
                    manga_id, selected_langs, include_nsfw
                )
                if not chapters:
                    state["error"] = "No Chapters Found For Selected Language(s)..."
                    state["stage"] = "error"
                    return
                items = []
                for display_name in chapters:
                    ch_id = chapter_map[display_name]
                    items.append({
                        "display": display_name,
                        "id": ch_id,
                        "num": chapter_nums[ch_id],
                        "lang": chapter_langs[ch_id],
                    })
                state["chapter_items"] = items
                state["chapter_selected"] = set()
                state["chapter_cursor"] = 0
                state["chapter_scroll"] = 0
                state["stage"] = "chapters"
            except Exception as e:
                state["error"] = str(e)
                state["stage"] = "error"
            finally:
                app.invalidate()

        threading.Thread(target=worker, daemon=True).start()

    def start_bulk_download(event):
        manga_id = state["manga_id"]
        archive_format = state["selected_format"]
        items = [
            state["chapter_items"][idx]
            for idx in sorted(state["chapter_selected"])
        ]
        state["stage"] = "downloading"
        state["progress_stage"] = "metadata"
        state["progress_current"] = 0
        state["progress_total"] = 0
        state["progress_label"] = ""
        state["chapter_index"] = 0
        state["chapter_total"] = len(items)
        state["saved_paths"] = []
        state["error"] = ""
        state["form_error"] = ""
        event.app.invalidate()

        def on_progress(progress_stage, current, total, label=""):
            state["progress_stage"] = progress_stage
            state["progress_current"] = current
            state["progress_total"] = total
            if label:
                state["progress_label"] = label
            app.invalidate()

        def worker():
            try:
                os.makedirs(manga_id, exist_ok=True)
                saved_paths = []
                for idx, item in enumerate(items, 1):
                    state["chapter_index"] = idx
                    state["progress_stage"] = "metadata"
                    state["progress_current"] = 0
                    state["progress_total"] = 0
                    state["progress_label"] = ""

                    chap_id = item["id"]
                    chap_num = item["num"]
                    chap_lang = item["lang"]

                    if is_chapter_number(chap_num):
                        zip_filename = os.path.join(manga_id, f"chapter-{chap_num}-{chap_lang}.{archive_format}")
                    else:
                        zip_filename = os.path.join(manga_id, f"{safe_filename(str(chap_num))}-{chap_lang}.{archive_format}")

                    zip_filename = zip_filename.lower()
                    saved = chapter_download(
                        chap_id, zip_filename, chap_num, chap_lang, archive_format,
                        progress_callback=on_progress
                    )
                    saved_paths.append(saved or zip_filename)
                    app.invalidate()

                state["saved_paths"] = saved_paths
                state["stage"] = "done"
                state["continue_choice"] = 0
            except Exception as e:
                state["error"] = str(e)
                state["stage"] = "error"
            finally:
                app.invalidate()

        threading.Thread(target=worker, daemon=True).start()

    @kb.add("up")
    def _(event):
        stage = state["stage"]
        if stage == "mode":
            state["mode_index"] = (state["mode_index"] - 1) % len(MODE_CHOICES)
            event.app.invalidate()
        elif stage == "format":
            state["format_index"] = (state["format_index"] - 1) % len(FORMAT_CHOICES)
            event.app.invalidate()
        elif stage == "languages":
            move_list("lang", -1, len(SUPPORTED_LANGS), event)
        elif stage == "chapters":
            move_list("chapter", -1, len(state["chapter_items"]), event)
        elif stage == "nsfw":
            state["nsfw_index"] = (state["nsfw_index"] - 1) % 2
            event.app.invalidate()
        elif stage == "done":
            state["continue_choice"] = (state["continue_choice"] - 1) % 2
            event.app.invalidate()

    @kb.add("down")
    def _(event):
        stage = state["stage"]
        if stage == "mode":
            state["mode_index"] = (state["mode_index"] + 1) % len(MODE_CHOICES)
            event.app.invalidate()
        elif stage == "format":
            state["format_index"] = (state["format_index"] + 1) % len(FORMAT_CHOICES)
            event.app.invalidate()
        elif stage == "languages":
            move_list("lang", 1, len(SUPPORTED_LANGS), event)
        elif stage == "chapters":
            move_list("chapter", 1, len(state["chapter_items"]), event)
        elif stage == "nsfw":
            state["nsfw_index"] = (state["nsfw_index"] + 1) % 2
            event.app.invalidate()
        elif stage == "done":
            state["continue_choice"] = (state["continue_choice"] + 1) % 2
            event.app.invalidate()

    @kb.add("left")
    def _(event):
        if state["stage"] == "nsfw":
            state["nsfw_index"] = (state["nsfw_index"] - 1) % 2
            event.app.invalidate()
        elif state["stage"] == "done":
            state["continue_choice"] = (state["continue_choice"] - 1) % 2
            event.app.invalidate()

    @kb.add("right")
    def _(event):
        if state["stage"] == "nsfw":
            state["nsfw_index"] = (state["nsfw_index"] + 1) % 2
            event.app.invalidate()
        elif state["stage"] == "done":
            state["continue_choice"] = (state["continue_choice"] + 1) % 2
            event.app.invalidate()

    @kb.add("backspace")
    def _(event):
        if state["stage"] == "input":
            state["input_value"] = state["input_value"][:-1]
            state["form_error"] = ""
            event.app.invalidate()

    @kb.add("enter")
    def _(event):
        stage = state["stage"]
        if stage == "mode":
            state["selected_mode"] = MODE_CHOICES[state["mode_index"]]
            state["selected_format"] = None
            state["format_index"] = 0
            state["form_error"] = ""
            state["stage"] = "format"
            event.app.invalidate()
        elif stage == "format":
            state["selected_format"] = FORMAT_CHOICES[state["format_index"]].lower()
            state["input_value"] = ""
            state["form_error"] = ""
            state["stage"] = "input"
            event.app.invalidate()
        elif stage == "input":
            value = state["input_value"].strip()
            if not value:
                label = "Chapter ID" if state["selected_mode"] == "Solo" else "Manga ID"
                state["form_error"] = f"{label} cannot be empty."
                event.app.invalidate()
                return
            state["input_value"] = value
            if state["selected_mode"] == "Solo":
                state["chapter_id"] = value
                start_solo_download(event)
            else:
                state["manga_id"] = value
                state["selected_langs"] = set()
                state["lang_cursor"] = 0
                state["lang_scroll"] = 0
                state["chapter_items"] = []
                state["chapter_selected"] = set()
                state["chapter_cursor"] = 0
                state["chapter_scroll"] = 0
                state["form_error"] = ""
                state["stage"] = "languages"
                event.app.invalidate()
        elif stage == "languages":
            if not state["selected_langs"]:
                state["form_error"] = "No Languages Selected..."
                event.app.invalidate()
                return
            state["form_error"] = ""
            state["nsfw_index"] = 1
            state["stage"] = "nsfw"
            event.app.invalidate()
        elif stage == "nsfw":
            start_fetch_chapters(event)
        elif stage == "chapters":
            if not state["chapter_selected"]:
                state["form_error"] = "No Chapters Selected..."
                event.app.invalidate()
                return
            state["form_error"] = ""
            start_bulk_download(event)
        elif stage == "done":
            if state["continue_choice"] == 0:
                reset_all(event)
            else:
                event.app.exit(result=state)
        elif stage == "error":
            reset_all(event)

    @kb.add("escape")
    def _(event):
        stage = state["stage"]
        if stage == "mode":
            event.app.exit(result=state)
        elif stage == "format":
            state["stage"] = "mode"
            state["selected_mode"] = None
            state["selected_format"] = None
            state["form_error"] = ""
            event.app.invalidate()
        elif stage == "input":
            state["stage"] = "format"
            state["selected_format"] = None
            state["form_error"] = ""
            event.app.invalidate()
        elif stage == "languages":
            state["stage"] = "input"
            state["form_error"] = ""
            event.app.invalidate()
        elif stage == "nsfw":
            state["stage"] = "languages"
            state["form_error"] = ""
            event.app.invalidate()
        elif stage == "chapters":
            state["stage"] = "nsfw"
            state["chapter_items"] = []
            state["chapter_selected"] = set()
            state["form_error"] = ""
            event.app.invalidate()
        elif stage == "done":
            event.app.exit(result=state)
        elif stage == "error":
            reset_all(event)

    @kb.add("c-c")
    @kb.add("c-q")
    def _(event):
        event.app.exit(result=state)

    @kb.add(Keys.Any)
    def _(event):
        stage = state["stage"]
        data = event.data
        if not data:
            return

        if stage == "input":
            if data.isprintable():
                state["input_value"] += data
                state["form_error"] = ""
                event.app.invalidate()
            return

        if stage == "mode":
            if data == "k":
                state["mode_index"] = (state["mode_index"] - 1) % len(MODE_CHOICES)
                event.app.invalidate()
            elif data == "j":
                state["mode_index"] = (state["mode_index"] + 1) % len(MODE_CHOICES)
                event.app.invalidate()
        elif stage == "format":
            if data == "k":
                state["format_index"] = (state["format_index"] - 1) % len(FORMAT_CHOICES)
                event.app.invalidate()
            elif data == "j":
                state["format_index"] = (state["format_index"] + 1) % len(FORMAT_CHOICES)
                event.app.invalidate()
        elif stage == "languages":
            if data == "k":
                move_list("lang", -1, len(SUPPORTED_LANGS), event)
            elif data == "j":
                move_list("lang", 1, len(SUPPORTED_LANGS), event)
            elif data == " ":
                code = SUPPORTED_LANGS[state["lang_cursor"]]
                if code in state["selected_langs"]:
                    state["selected_langs"].remove(code)
                else:
                    state["selected_langs"].add(code)
                state["form_error"] = ""
                event.app.invalidate()
        elif stage == "chapters":
            if data == "k":
                move_list("chapter", -1, len(state["chapter_items"]), event)
            elif data == "j":
                move_list("chapter", 1, len(state["chapter_items"]), event)
            elif data == " ":
                idx = state["chapter_cursor"]
                if idx in state["chapter_selected"]:
                    state["chapter_selected"].remove(idx)
                else:
                    state["chapter_selected"].add(idx)
                state["form_error"] = ""
                event.app.invalidate()
        elif stage == "nsfw":
            if data in ("h", "k"):
                state["nsfw_index"] = 0
                event.app.invalidate()
            elif data in ("l", "j"):
                state["nsfw_index"] = 1
                event.app.invalidate()
        elif stage == "done":
            if data in ("h", "k"):
                state["continue_choice"] = 0
                event.app.invalidate()
            elif data in ("j", "l"):
                state["continue_choice"] = 1
                event.app.invalidate()

    app = Application(
        layout=Layout(Window(
            content=FormattedTextControl(render),
            always_hide_cursor=True,
        )),
        key_bindings=kb,
        style=TUI_STYLE,
        full_screen=True,
        mouse_support=False,
        refresh_interval=0.2,
    )
    return app.run()

# ╔══════════════════════════════════════════════════════════════╗
# ║                            MAIN                              ║
# ╚══════════════════════════════════════════════════════════════╝

def main():
    if sys.stdin.isatty() and sys.stdout.isatty():
        run_tui()
        print("✦ Goodbye!")
        return
    run_legacy()

if __name__ == "__main__":
    main()
