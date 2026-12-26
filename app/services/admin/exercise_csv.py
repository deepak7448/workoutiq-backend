"""Exercises as CSV (API.md §19 "Exercises CSV"): export with the list's filters, and import in two steps:
a preview that saves nothing, then apply. Every imported row goes through the single create / update's own
checks (AdminContentService), so an import can do nothing a form couldn't. Media and muscles aren't imported.

The file is checked by its bytes only (ARCHITECTURE §11a): no known file type, UTF-8 text, no control
characters, none of the upload markers; anything else is refused. Cells that a spreadsheet would run as a
formula are written with a leading `'`, which import takes off again, so export → edit → import round-trips.
"""

import asyncio
import csv
import io
import json
import re
import secrets
from collections.abc import AsyncIterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import islice
from typing import Any

from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy.exc import OperationalError

from app.core.errors import AppError, field_error, field_problem, fields_of
from app.core.messages import ErrorCode, FieldError
from app.models.catalogue import Exercise
from app.repositories import admin_content as repo
from app.schemas import admin_content as io_
from app.schemas.admin_content import ExerciseFilters, ExerciseInput
from app.services.admin.content import (
    AdminContentService,
    Fields,
    exercise_input,
    exercise_view,
    mapping_of,
    mark_edited,
)
from app.services.admin.people import conflict
from app.services.auth import Caller
from app.services.file_checks import CHECK_THREAD, FileRefused, has_marker, log_refusal, sniff_type
from app.services.image_body import read_image

# Bounds of one request's work (code, not settings: memory and time). The same for both ways, so any export
# can be imported again.
MAX_ROWS = 1_000
MAX_FILE_BYTES = 4 * 1024 * 1024
# How long a preview can be applied.
PREVIEW_TTL = timedelta(minutes=15)
# A preview row shows at most this much of a cell's id and name (a cell can hold 128 KB).
SHOWN_CHARACTERS = 120
# How long an import waits for exercises someone else is saving: then a preview is 503 (try again) and apply
# 409 `import_outdated` (preview again), instead of a request that hangs.
LOCK_TIMEOUT = timedelta(seconds=5)

# The single create / update's fields, in its order, after the exercise's id.
WRITABLE = tuple(ExerciseInput.model_fields)
COLUMNS = ("id", *WRITABLE)
# Shown in an export, ignored by an import (they have their own screens and permissions).
READ_ONLY = ("status", "primary_muscles", "secondary_muscles", "image", "video", "updated")
ALL_COLUMNS = (*COLUMNS, *READ_ONLY)
# One item per line in the cell.
LISTS = frozenset(
    {"equipment_ids", "movement_steps", "common_mistakes", "safety", "primary_muscles", "secondary_muscles"}
)
# What a spreadsheet runs as a formula when a cell starts with it (OWASP "CSV injection"), after any spaces;
# full-width forms too, which some input methods and locales turn into the plain ones on edit.
FORMULA_START = ("=", "+", "-", "@", "\uff1d", "\uff0b", "\uff0d", "\uff20")
# Text has none of these (tab, line feed and carriage return are fine): such bytes mean a binary file.
CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def runs_as_formula(text: str) -> bool:
    # A leading tab or carriage return is stripped by some spreadsheets before they look.
    return text.startswith(("\t", "\r")) or text.lstrip().startswith(FORMULA_START)


def safe_cell(text: str) -> str:
    return "'" + text if runs_as_formula(text) else text


def plain_cell(text: str) -> str:
    """`safe_cell` undone."""
    return text[1:] if text.startswith("'") and runs_as_formula(text[1:]) else text


def cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "\n".join(value)
    return str(value)


def export_record(row: Exercise) -> list[str]:
    view = exercise_view(row).model_dump(mode="json")
    mapping = mapping_of(row)
    values = {
        **{name: view[name] for name in COLUMNS},
        "status": view["status"],
        "primary_muscles": mapping.primary,
        "secondary_muscles": mapping.secondary,
        "image": view["media"]["image"]["status"],
        "video": view["media"]["video"]["status"],
        "updated": view["updated"],
    }
    return [safe_cell(cell(values[name])) for name in ALL_COLUMNS]


def csv_lines(records: list[list[str]]) -> Iterator[str]:
    """The header, then one CSV line per record (RFC 4180: CRLF, quoted where needed)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    for record in [list(ALL_COLUMNS), *records]:
        writer.writerow(record)
        yield buffer.getvalue()
        buffer.seek(0)
        buffer.truncate()


# The import template's example: a new exercise (empty id), the "Kettlebell floor press" row of the admin's
# sample file. Read-only columns stay empty.
TEMPLATE_EXAMPLE: dict[str, Any] = {
    "name": "Kettlebell floor press",
    "slug": "kettlebell-floor-press",
    "category": "chest",
    "description": "A chest press lying on the floor with a kettlebell in each hand. The floor stops the "
    "elbows, so the shoulders stay safe.",
    "difficulty": "beginner",
    "exercise_type": "compound",
    "equipment_ids": ["kettlebells"],
    "equipment_match": "all",
    "starting_position": "Lie on your back with knees bent, a kettlebell in each hand, upper arms on the "
    "floor.",
    "movement_steps": [
        "Press both kettlebells up until your arms are straight.",
        "Lower them slowly until your upper arms touch the floor.",
        "Pause, then press again.",
    ],
    "breathing": "Breathe in as you lower and breathe out as you press.",
    "common_mistakes": ["Dropping the arms onto the floor.", "Letting the wrists bend back."],
    "safety": ["Start light: getting heavy kettlebells into place is the hard part."],
    "recommended_sets": "3",
    # Ranges are written with an en dash, as in the seed.
    "recommended_reps": "8–12",  # noqa: RUF001
    "recommended_rest": "60–90 s",  # noqa: RUF001
}


def template_csv() -> str:
    """The export's header and one example new row, for staff to fill in and import."""
    example = [safe_cell(cell(TEMPLATE_EXAMPLE.get(name))) for name in ALL_COLUMNS]
    return "".join(csv_lines([example]))


# --- import ---


@dataclass
class ImportLine:
    row: int  # as a spreadsheet numbers it (the header is 1)
    id: str | None
    name: str
    body: ExerciseInput | None  # None when its cells don't make a valid body
    fields: Fields = field(default_factory=dict)


@dataclass
class Outcome:
    line: ImportLine
    action: str  # create | update | unchanged | error
    fields: Fields
    # The exercise's last admin edit when the preview read it: apply checks nobody saved it since.
    version: str | None


def text_of(data: bytes) -> str:
    """The file as text, or FileRefused: only the bytes decide (never a name or a declared type)."""
    if sniff_type(data) is not None:  # a known file type (a spreadsheet, a PDF, JSON, XML, …), not CSV
        raise FileRefused(ErrorCode.FILE_TYPE_NOT_ALLOWED)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise FileRefused(ErrorCode.FILE_TYPE_NOT_ALLOWED) from None
    if CONTROL_CHARACTERS.search(text):
        raise FileRefused(ErrorCode.FILE_TYPE_NOT_ALLOWED)
    if has_marker(data):
        raise FileRefused(ErrorCode.FILE_HAS_HIDDEN_CONTENT)
    return text


def records_of(text: str) -> Iterator[list[str]]:
    """The non-blank records, one at a time, so reading stops at the row cap instead of holding them all."""
    try:
        for record in csv.reader(io.StringIO(text, newline=""), strict=True):
            if any(value.strip() for value in record):
                yield record
    except csv.Error:
        raise FileRefused(ErrorCode.FILE_UNREADABLE) from None


def check_header(header: list[str]) -> None:
    problems: Fields = {}
    for name in COLUMNS:
        if name not in header:
            problems[f"columns.{name}"] = field_problem(FieldError.FIELD_REQUIRED)
    for n, name in enumerate(header):
        if name not in ALL_COLUMNS or header.index(name) != n:  # unknown or twice
            problems[f"columns[{n}]"] = field_problem(FieldError.FIELD_INVALID)
    if problems:
        raise AppError(ErrorCode.VALIDATION_FAILED, fields=problems)


def import_line(row: int, header: list[str], record: list[str]) -> ImportLine:
    if len(record) != len(header):
        return ImportLine(row, None, "", None, {"row": field_problem(FieldError.FIELD_INVALID)})
    values = {
        name: plain_cell(value.replace("\r\n", "\n")) for name, value in zip(header, record, strict=True)
    }
    raw = {
        name: values[name].split("\n") if name in LISTS and values[name] else values[name]
        for name in WRITABLE
    }
    line = ImportLine(row, values["id"].strip() or None, values["name"].strip(), None)
    try:
        line.body = ExerciseInput.model_validate(raw)
    except ValidationError as error:
        line.fields = fields_of(error.errors())
    return line


def import_lines(data: bytes) -> list[ImportLine]:
    """CPU work on up to 4 MB: run in CHECK_THREAD."""
    records = records_of(text_of(data))
    first = next(records, None)
    rows = list(islice(records, MAX_ROWS + 1))  # reading stops one past the cap
    if first is None:
        raise field_error("rows", FieldError.FIELD_REQUIRED)
    # A longer header always has an unknown or repeated column among these, so the rest needn't be checked.
    header = [name.strip() for name in first[: len(ALL_COLUMNS) + 1]]
    check_header(header)
    if len(rows) > MAX_ROWS:
        raise field_error("rows", FieldError.TOO_LARGE, max=MAX_ROWS)
    if not rows:
        raise field_error("rows", FieldError.FIELD_REQUIRED)
    return [import_line(n, header, record) for n, record in enumerate(rows, start=2)]


def counts_of(outcomes: list[Outcome]) -> io_.ImportCounts:
    actions = [outcome.action for outcome in outcomes]
    return io_.ImportCounts(
        create=actions.count("create"),
        update=actions.count("update"),
        unchanged=actions.count("unchanged"),
        error=actions.count("error"),
    )


def preview_key(token: str) -> str:
    return f"admin_import:{token}"


class ExerciseCsvService:
    def __init__(self, content: AdminContentService, redis: Redis) -> None:
        self.content = content
        self.session = content.session
        self.redis = redis

    async def export(self, filters: ExerciseFilters) -> Iterator[str]:
        """422 `rows` `too_large` when more than MAX_ROWS match (narrow the filters)."""
        total, rows = await repo.exercises_for_export(self.session, filters, MAX_ROWS)
        if total > MAX_ROWS:
            raise field_error("rows", FieldError.TOO_LARGE, max=MAX_ROWS)
        return csv_lines([export_record(row) for row in rows])

    async def preview(self, caller: Caller, body: AsyncIterable[bytes]) -> io_.ImportPreview:
        """What applying the file would do, row by row; nothing is saved. A token to apply it only when
        no row has an error."""
        await self.session.commit()  # no transaction held while the file comes in
        try:
            data = await read_image(body, MAX_FILE_BYTES)  # read capped and timed, like an image
        except FileRefused as refused:
            raise AppError(refused.reason) from None
        try:
            lines = await asyncio.get_running_loop().run_in_executor(CHECK_THREAD, import_lines, data)
        except FileRefused as refused:
            log_refusal(refused, data)
            raise AppError(refused.reason) from None
        staff_id = str(caller.user.id)  # the rollback expires the caller's row
        # Without the exercises lock: it saves nothing, and apply checks everything again under it. (Rows it
        # changes are still locked until the rollback, as any UPDATE does.)
        outcomes = await self.run(caller, lines, lock=False)
        await self.session.rollback()
        counts = counts_of(outcomes)
        rows = [
            io_.ImportRow(
                row=o.line.row,
                id=o.line.id[:SHOWN_CHARACTERS] if o.line.id else None,
                name=o.line.name[:SHOWN_CHARACTERS],
                action=o.action,
                fields=o.fields,
            )
            for o in outcomes
        ]
        if counts.error:
            return io_.ImportPreview(token=None, expires_at=None, counts=counts, rows=rows)
        token = secrets.token_urlsafe(24)
        saved = {
            "staff": staff_id,
            "lines": [
                {"row": o.line.row, "id": o.line.id, "body": o.line.body.model_dump()}
                for o in outcomes
                if o.line.body
            ],
            "expect": [[o.action, o.version] for o in outcomes],
        }
        await self.redis.set(preview_key(token), json.dumps(saved), ex=PREVIEW_TTL)
        expires_at = datetime.now(UTC) + PREVIEW_TTL
        return io_.ImportPreview(token=token, expires_at=expires_at, counts=counts, rows=rows)

    async def apply(self, caller: Caller, token: str) -> io_.ImportCounts:
        """The preview's changes in one transaction, if nothing changed since it (else 409
        `import_outdated` and nothing is saved). A token is used once; another person's is not found."""
        raw = await self.redis.getdel(preview_key(token))
        saved = json.loads(raw) if raw else None
        if saved is None or saved["staff"] != str(caller.user.id):
            raise AppError(ErrorCode.NOT_FOUND)
        lines = [
            ImportLine(
                item["row"], item["id"], item["body"]["name"], ExerciseInput.model_validate(item["body"])
            )
            for item in saved["lines"]
        ]
        try:
            outcomes = await self.run(caller, lines, lock=True)
        except OperationalError as error:
            if not repo.lock_failed(error):
                raise
            await self.session.rollback()
            raise conflict("import_outdated") from None
        if [[o.action, o.version] for o in outcomes] != saved["expect"]:
            await self.session.rollback()
            raise conflict("import_outdated")
        counts = counts_of(outcomes)
        if counts.create or counts.update:
            await self.content.save()
        return counts

    async def run(self, caller: Caller, lines: list[ImportLine], lock: bool) -> list[Outcome]:
        """Every line as the single create / update would save it, in this transaction (the caller commits
        or rolls back): later rows see earlier ones, so a name used twice in the file is caught too. `lock`
        takes the single update's locks, for a run that is saved."""
        # The exercises to update, read and locked in one go, before the exercises lock (the single update's
        # order, so the two never wait for each other).
        await repo.lock_timeout(self.session, LOCK_TIMEOUT)
        existing = await repo.exercises_by_key(self.session, {line.id for line in lines if line.id}, lock)
        if lock:
            await repo.lock(self.session, "admin:exercises")
        return [await self.run_line(caller, line, existing) for line in lines]

    async def run_line(self, caller: Caller, line: ImportLine, existing: dict[str, Exercise]) -> Outcome:
        if line.body is None:
            return Outcome(line, "error", line.fields, None)
        row = None
        if line.id is not None:
            # Popped: a second row for the same exercise is an error too.
            row = existing.pop(line.id, None)
            if row is None:  # unknown, archived, or already in the file
                return Outcome(line, "error", {"id": field_problem(FieldError.FIELD_INVALID)}, None)
        version = row.admin_edited_at.isoformat() if row and row.admin_edited_at else None
        if row and exercise_input(row) == line.body:
            return Outcome(line, "unchanged", {}, version)
        try:
            await self.content.check_exercise(
                line.body, row.id if row else None, full=bool(row and row.status == "published")
            )
        except AppError as error:
            return Outcome(line, "error", error.fields, version)
        if row is None:
            row = await self.content.new_exercise(caller, line.body)
            await self.content.record(caller, "exercise.create", "exercise", row.key, via="import")
            return Outcome(line, "create", {}, version)
        await self.content.fill_exercise(row, line.body)
        mark_edited(row, caller)
        await self.content.record(caller, "exercise.edit", "exercise", row.key, via="import")
        return Outcome(line, "update", {}, version)
