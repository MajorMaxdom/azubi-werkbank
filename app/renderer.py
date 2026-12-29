"""Turn validated catalogs into HTML: markdown, durations, day load, numbering,
task hashes, per-workbook theme CSS and the Jinja2 environment."""

from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_EVEN, Decimal
from functools import cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markdown_it import MarkdownIt
from markupsafe import Markup

from app import __version__
from app.i18n import ROOT, Translator, get_translator
from app.models.catalog import DURATION_PATTERN, Catalog, Day, Module, Task
from app.models.progress import Progress, TaskProgress
from app.theme import theme_css, theme_hash

APP_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = APP_DIR / "templates"
STATIC_DIR = APP_DIR / "static"

# --------------------------------------------------------------------------- markdown

# CommonMark with raw HTML disabled: "<b>" in catalog text is shown literally.
_md = MarkdownIt("commonmark", {"html": False})


def render_markdown(text: str | None) -> Markup:
    return Markup(_md.render(text or ""))


def render_markdown_inline(text: str | None) -> Markup:
    return Markup(_md.renderInline(text or ""))


# --------------------------------------------------------------------------- durations

_DURATION_RE = re.compile(DURATION_PATTERN)


def parse_duration(value: str | None) -> int:
    """Return minutes for a duration like ``45m``, ``1h`` or ``1h30m`` (None -> 0)."""
    if not value:
        return 0
    match = _DURATION_RE.fullmatch(value)
    if not match:
        raise ValueError(f"Invalid duration: {value!r}")
    hours, minutes = match.groups()
    total = int(hours[:-1]) * 60 if hours else 0
    total += int(minutes[:-1]) if minutes else 0
    return total


def format_hours(minutes: int) -> str:
    """German hour figure with one decimal, e.g. 150 -> "2,5", 180 -> "3", 195 -> "3,2"."""
    hours = (Decimal(minutes) / Decimal(60)).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
    text = f"{hours:f}"
    if text.endswith(".0"):
        text = text[:-2]
    return text.replace(".", ",")


def day_load_text(task_count: int, minutes: int, t: Translator) -> str:
    tasks = t("day.tasks", count=task_count)
    if not minutes:
        return tasks
    return t("day.load", tasks=tasks, hours=format_hours(minutes))


# --------------------------------------------------------------------------- hashing


def task_hash(task: Task) -> str:
    """SHA-256 of the normalized task content, excluding trainer-only data."""
    # Solutions are left out so that adding them does not mark tasks as changed.
    # Later additions stay out while unused, so existing hashes do not change.
    payload = task.model_dump(
        mode="json", exclude={"trainer": True, "answers": {"__all__": {"correct"}}}
    )
    for answer in payload.get("answers", []):
        for key in ("columns", "rows"):
            if answer.get(key) is None:
                answer.pop(key, None)
    normalized = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- view model


@dataclass
class TaskView:
    task: Task
    number: str
    minutes: int
    hash: str


@dataclass
class ModuleView:
    module: Module
    tasks: list[TaskView]
    index: int = 0  # 1-based position in the workbook


@dataclass
class DayView:
    """One day, or the single unnamed group of a workbook without days."""

    day: Day | None
    index: int
    label: str
    nav_tag: str
    nav_label: str
    task_count: int
    minutes: int
    load: str
    modules: list[ModuleView]


@dataclass
class WorkbookView:
    catalog: Catalog
    days: list[DayView]
    task_count: int
    theme_css: str
    theme_hash: str
    tasks_by_id: dict[str, TaskView] = field(default_factory=dict)

    @property
    def meta(self):
        return self.catalog.workbook

    @property
    def modules(self) -> list[ModuleView]:
        return [m for d in self.days for m in d.modules]


def build_view(catalog: Catalog, t: Translator | None = None) -> WorkbookView:
    t = t or get_translator()
    days: list[DayView] = []
    by_id: dict[str, TaskView] = {}
    module_index = 0

    def module_views(modules) -> list[ModuleView]:
        nonlocal module_index
        result = []
        for module in modules:
            module_index += 1
            views = []
            for position, task in enumerate(module.tasks, start=1):
                view = TaskView(
                    task=task,
                    number=task.number or f"{module_index}.{position}",
                    minutes=parse_duration(task.duration),
                    hash=task_hash(task),
                )
                views.append(view)
                by_id[task.id] = view
            result.append(ModuleView(module=module, tasks=views, index=module_index))
        return result

    def totals(modules: list[ModuleView]) -> tuple[int, int]:
        tasks = [tv for m in modules for tv in m.tasks]
        return len(tasks), sum(tv.minutes for tv in tasks)

    for d_index, day in enumerate(catalog.days, start=1):
        modules = module_views(day.modules)
        count, minutes = totals(modules)
        days.append(
            DayView(
                day=day,
                index=d_index,
                label=t("day.optional") if day.optional else t("day.label", n=d_index),
                nav_tag=day.nav_tag or str(d_index),
                nav_label=day.nav_label or day.title,
                task_count=count,
                minutes=minutes,
                load=day_load_text(count, minutes, t),
                modules=modules,
            )
        )
    if not catalog.days:
        modules = module_views(catalog.modules)
        count, minutes = totals(modules)
        days.append(
            DayView(None, 1, "", "", "", count, minutes, day_load_text(count, minutes, t), modules)
        )
    css = theme_css(catalog.workbook.stylesheet)
    return WorkbookView(
        catalog=catalog,
        days=days,
        task_count=len(by_id),
        theme_css=css,
        theme_hash=theme_hash(css),
        tasks_by_id=by_id,
    )


# --------------------------------------------------------------------------- templates


@cache
def _icon_svg(name: str) -> str:
    if not re.fullmatch(r"[a-z0-9-]+", name):
        raise ValueError(f"Invalid icon name: {name!r}")
    svg = (STATIC_DIR / "icons" / f"{name}.svg").read_text(encoding="utf-8")
    svg = re.sub(r"<!--.*?-->\s*", "", svg, flags=re.S)
    svg = re.sub(r"\s+", " ", svg).strip()
    return svg.replace("<svg ", '<svg aria-hidden="true" focusable="false" ', 1).replace(
        'class="lucide ', 'class="icon lucide ', 1
    )


def asset_url(path: str) -> str:
    """Address of a static file, changing with every release."""
    return f"/static/{path}?v={__version__}"


def icon(name: str) -> Markup:
    return Markup(_icon_svg(name))


def create_environment(t: Translator | None = None) -> Environment:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES_DIR),
        autoescape=select_autoescape(default=True, default_for_string=True),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.globals["t"] = t or get_translator()
    env.globals["icon"] = icon
    env.globals["asset"] = asset_url
    env.filters["md"] = render_markdown
    env.filters["md_inline"] = render_markdown_inline
    env.filters["textarea_rows"] = textarea_rows
    env.filters["de_date"] = german_date
    env.filters["de_datetime"] = german_datetime
    env.filters["answer_text"] = answer_text
    return env


# Time zone for every date/time shown to users. Servers usually run in UTC,
# so the zone is configured explicitly (config key ``timezone``).
DEFAULT_TIMEZONE = "Europe/Berlin"
_display_tz = ZoneInfo(DEFAULT_TIMEZONE)


def set_display_timezone(name: str) -> None:
    global _display_tz
    _display_tz = ZoneInfo(name)


def local_now() -> datetime:
    return datetime.now(_display_tz)


def _local(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(_display_tz)


UPLOAD_NAME_RE = re.compile(r"[0-9a-f]{16}\.(png|jpg|gif|webp)")


def answer_text(value) -> str:
    """Readable form of a stored answer (orphaned answers)."""
    if isinstance(value, str):
        return value
    if value and isinstance(value[0], list):
        return "\n".join(" | ".join(row) for row in value)
    return ", ".join(value)


def german_date(value) -> str:
    """ISO date or datetime -> ``dd.mm.yyyy`` (datetimes in the display time zone)."""
    if not value:
        return ""
    if isinstance(value, datetime):
        return _local(value).strftime("%d.%m.%Y")
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    try:
        return date.fromisoformat(str(value)).strftime("%d.%m.%Y")
    except ValueError:
        return str(value)


def german_datetime(value: datetime | None, seconds: bool = False) -> str:
    """Datetime -> ``dd.mm.yyyy HH:MM`` in the display time zone."""
    if not value:
        return ""
    return _local(value).strftime("%d.%m.%Y %H:%M:%S" if seconds else "%d.%m.%Y %H:%M")


def textarea_rows(height: int | None) -> int:
    """Approximate a min-height in px as textarea rows (inline styles are forbidden by CSP)."""
    if not height:
        return 4
    return max(2, round(height / 24))


# --------------------------------------------------------------------------- static output

_CSS_URL_RE = re.compile(r"url\(\"?(\.\./fonts/[A-Za-z0-9._-]+)\"?\)")


def _data_uri(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if path.suffix == ".woff2":
        mime = "font/woff2"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"


def inline_base_css() -> str:
    """fonts.css (with fonts embedded) + tokens.css + app.css, for offline files."""
    css_dir = STATIC_DIR / "css"
    parts = []
    for name in ("fonts.css", "tokens.css", "app.css"):
        css = (css_dir / name).read_text(encoding="utf-8")
        css = _CSS_URL_RE.sub(lambda m: f'url("{_data_uri(css_dir / m.group(1))}")', css)
        parts.append(css)
    return "\n".join(parts)


def static_asset_url(workbooks_dir: Path):
    """Asset resolver for offline files: embed images as data URIs when present."""

    def resolve(src: str) -> str:
        path = (workbooks_dir / src).resolve()
        assets = (workbooks_dir / "assets").resolve()
        if path.is_relative_to(assets) and path.is_file():
            return _data_uri(path)
        return src

    return resolve


@dataclass
class ReviewContext:
    """The apprentice a Fachbetreuer is looking at (review view and trainer export)."""

    username: str
    user: Any
    supervisors: dict[str, str]  # task id -> Fachbetreuer display name
    names: dict[str, str]  # username -> display name
    orphans: list

    def name(self, username: str | None) -> str:
        if not username:
            return ""
        return self.names.get(username, username)


@dataclass
class ExportInfo:
    """Header data of an exported snapshot."""

    name: str  # whose workbook (display name), empty for a blank workbook
    username: str
    exported_at: datetime


def render_static(
    catalog: Catalog,
    *,
    trainer: bool = True,
    workbooks_dir: Path | None = None,
    t: Translator | None = None,
    progress: Progress | None = None,
    export: ExportInfo | None = None,
    review: ReviewContext | None = None,
    view: WorkbookView | None = None,
    names: dict[str, str] | None = None,
    uploads_dir: Path | None = None,
) -> str:
    """Render a self-contained HTML file with tokens, theme and fonts inlined.

    Without ``export`` this is the authoring preview (``werkbank render``).
    With ``export`` it is a print-friendly snapshot of one user's answers.
    ``names`` maps usernames to display names (authors of messages and reviews).
    """
    env = create_environment(t)
    view = view or build_view(catalog, t)
    pv = build_progress_view(view, progress, editable=False)
    pv.uploads_dir = uploads_dir
    template = env.get_template("workbook.html")
    return template.render(
        wb=view,
        is_trainer=trainer,
        static=True,
        export=export,
        review=review,
        names=names or {},
        inline_css=Markup(inline_base_css()),
        inline_theme=Markup(view.theme_css),
        asset_url=static_asset_url(workbooks_dir or ROOT / "workbooks"),
        pv=pv,
    )


# --------------------------------------------------------------------------- progress state


def choice_result(answer, value) -> bool | None:
    """Whether a choice answer is right; None without solution or without answer."""
    if not answer.correct or not value:
        return None
    given = set(value) if isinstance(value, list) else {value}
    return given == set(answer.correct)


@dataclass
class ProgressView:
    """A user's saved state as seen by the templates (empty when there is none)."""

    progress: Progress | None = None
    editable: bool = False
    total: int = 0
    task_hashes: dict[str, str] = field(default_factory=dict)
    uploads_dir: Path | None = None  # set for offline files: embed images from here

    def task(self, task_id: str) -> TaskProgress | None:
        return self.progress.tasks.get(task_id) if self.progress else None

    def answer(self, task_id: str, answer_id: str):
        tp = self.task(task_id)
        return tp.answers.get(answer_id) if tp else None

    def answer_for(self, task_id: str, answer):
        """The saved value if it still fits the answer type (types may change in
        the catalog after an answer was saved); otherwise None."""
        value = self.answer(task_id, answer.id)
        if answer.type == "table":
            width = len(answer.columns or [])
            fits = isinstance(value, list) and all(
                isinstance(row, list) and len(row) == width for row in value
            )
            return value if fits else None
        multi = answer.type in ("checklist", "image") or (
            answer.type == "choice" and answer.multiple
        )
        if multi:
            fits = isinstance(value, list) and all(isinstance(v, str) for v in value)
            return value if fits else None
        return value if isinstance(value, str) else None

    def table_rows(self, task_id: str, answer) -> list[list[str]]:
        saved = self.answer_for(task_id, answer) or []
        width = len(answer.columns or [])
        missing = max(0, (answer.rows or 3) - len(saved))
        return [*saved, *([""] * width for _ in range(missing))]

    def image_url(self, name: str) -> str:
        """Where an uploaded image is shown from (a data URI in exported files)."""
        if self.uploads_dir is not None:
            path = self.uploads_dir / name
            return _data_uri(path) if UPLOAD_NAME_RE.fullmatch(name) and path.is_file() else ""
        p = self.progress
        return f"/workbooks/{p.workbook}/uploads/{p.user}/{name}" if p else ""

    def check(self, task_id: str, answer) -> bool | None:
        """Result of an auto-checked choice; None until the task is marked done."""
        if not self.is_done(task_id):
            return None
        return choice_result(answer, self.answer_for(task_id, answer))

    def header(self, field_id: str) -> str:
        return self.progress.header.get(field_id, "") if self.progress else ""

    def is_done(self, task_id: str) -> bool:
        tp = self.task(task_id)
        return bool(tp and tp.done)

    def review_status(self, task_id: str) -> str | None:
        tp = self.task(task_id)
        return tp.review.status if tp and tp.review else None

    def changed(self, task_id: str) -> bool:
        """The task changed in the catalog after the user last worked on it."""
        tp = self.task(task_id)
        current = self.task_hashes.get(task_id)
        return bool(tp and tp.task_hash and current and tp.task_hash != current)

    @property
    def done(self) -> int:
        if not self.progress:
            return 0
        return self.progress.done_count(set(self.task_hashes))

    @property
    def percent(self) -> int:
        return round(self.done * 100 / self.total) if self.total else 0


def build_progress_view(
    view: WorkbookView, progress: Progress | None, *, editable: bool
) -> ProgressView:
    return ProgressView(
        progress=progress,
        editable=editable,
        total=view.task_count,
        task_hashes={tid: tv.hash for tid, tv in view.tasks_by_id.items()},
    )
