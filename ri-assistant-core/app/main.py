"""State core for RI Assistant.

The service contains no bot, calendar, or AI credentials. n8n remains the
integration layer; it sends only chat id, callback data, and transcription.
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
import json
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from openai import OpenAI, OpenAIError

APP_KEY = os.environ.get("RI_ASSISTANT_CORE_KEY", "")
DB_PATH = Path(os.environ.get("RI_ASSISTANT_DB", "/data/assistant.db"))
EDIT_TTL_SECONDS = 30 * 60
PLAN_CONTEXT_TTL_SECONDS = 6 * 60 * 60
MOSCOW = ZoneInfo("Europe/Moscow")
RESPONSES_MODEL = os.environ.get("OPENAI_RESPONSES_MODEL", "gpt-4.1-mini")

app = FastAPI(title="RI Assistant Core", version="0.1.0")


class BeginEdit(BaseModel):
    chat_id: str | int
    event_id: str


class ResolveVoice(BaseModel):
    chat_id: str | int
    transcript: str = Field(min_length=1, max_length=8000)


class CompleteEdit(BaseModel):
    chat_id: str | int
    event_id: str


class CalendarInterval(BaseModel):
    start: str
    end: str
    location: str = ""
    all_day: bool = False


class DayTask(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    duration_minutes: int = Field(default=60, ge=15, le=480)
    location: str = Field(default="", max_length=300)
    start: str = Field(default="", max_length=64)


class DayPlanRequest(BaseModel):
    chat_id: str | int | None = None
    date: str
    tasks: list[DayTask] = Field(min_length=1, max_length=20)
    calendar: list[CalendarInterval] = Field(default_factory=list, max_length=100)
    work_start: str = "08:00"
    work_end: str = "23:00"
    event_buffer_minutes: int = Field(default=30, ge=0, le=120)


class CalendarContextEvent(BaseModel):
    event_id: str
    title: str
    start: str
    end: str
    location: str = ""


class VoiceInterpretRequest(BaseModel):
    chat_id: str | int
    transcript: str = Field(min_length=1, max_length=8000)
    calendar: list[CalendarContextEvent] = Field(default_factory=list, max_length=100)
    timezone: str = "Europe/Moscow"


VOICE_ACTIONS = (
    "calendar_create",
    "calendar_update",
    "calendar_cancel",
    "calendar_search",
    "day_plan",
    "day_task_create",
    "note_save",
    "clarify",
)


class VoiceAction(BaseModel):
    action: Literal[
        "calendar_create", "calendar_update", "calendar_cancel", "calendar_search",
        "day_plan", "day_task_create", "note_save", "clarify",
    ]
    arguments: dict


def tool_schema(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": required or [],
            "additionalProperties": False,
        },
    }


VOICE_TOOLS = [
    tool_schema("calendar_create", "Create one calendar event only when date and time are clear.", {"title": {"type": "string"}, "start": {"type": "string"}, "end": {"type": "string"}, "location": {"type": "string"}}, ["title", "start", "end"]),
    tool_schema("calendar_update", "Update one identified event. Use its event_id from calendar context.", {"event_id": {"type": "string"}, "title": {"type": "string"}, "start": {"type": "string"}, "end": {"type": "string"}, "location": {"type": "string"}}, ["event_id"]),
    tool_schema("calendar_cancel", "Cancel one identified event. Use its event_id from calendar context.", {"event_id": {"type": "string"}}, ["event_id"]),
    tool_schema("calendar_search", "Find events before proposing a change or cancellation when no single event is identified.", {"operation": {"type": "string", "enum": ["update", "cancel", "find"]}, "query": {"type": "string"}, "date_hint": {"type": "string"}}, ["operation", "query"]),
    tool_schema("day_plan", "Propose slots for several tasks without creating events until the user confirms. Preserve any explicitly stated task time in start as an ISO 8601 datetime.", {"date": {"type": "string"}, "tasks": {"type": "array", "items": {"type": "object", "properties": {"title": {"type": "string"}, "duration_minutes": {"type": "integer"}, "location": {"type": "string"}, "start": {"type": "string"}}, "required": ["title"]}}}, ["date", "tasks"]),
    tool_schema("day_task_create", "Create an all-day task without a fixed time.", {"title": {"type": "string"}, "date": {"type": "string"}}, ["title", "date"]),
    tool_schema("note_save", "Save a dictated note without creating a calendar event.", {"content": {"type": "string"}, "title": {"type": "string"}}, ["content"]),
    tool_schema("clarify", "Ask one short Russian clarification when a safe action cannot be determined.", {"question": {"type": "string"}}, ["question"]),
]


def require_key(key: str | None) -> None:
    if APP_KEY and key != APP_KEY:
        raise HTTPException(status_code=401, detail="unauthorized")


@contextmanager
def connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    try:
        db.execute(
            """CREATE TABLE IF NOT EXISTS pending_edits (
                chat_id TEXT PRIMARY KEY,
                event_id TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS recent_plans (
                chat_id TEXT PRIMARY KEY,
                task_json TEXT NOT NULL,
                plan_date TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS recent_events (
                chat_id TEXT PRIMARY KEY,
                event_json TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS recent_options (
                chat_id TEXT PRIMARY KEY,
                options_json TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            )"""
        )
        yield db
        db.commit()
    finally:
        db.close()


def save_recent_plan(chat_id: str | int, date: str, task: DayTask) -> None:
    with connection() as db:
        db.execute(
            "INSERT OR REPLACE INTO recent_plans(chat_id, task_json, plan_date, expires_at) VALUES (?, ?, ?, ?)",
            (str(chat_id), json.dumps(task.model_dump(), ensure_ascii=False), date, int(time.time()) + PLAN_CONTEXT_TTL_SECONDS),
        )


def recent_plan(chat_id: str | int) -> dict | None:
    with connection() as db:
        row = db.execute("SELECT task_json, plan_date, expires_at FROM recent_plans WHERE chat_id = ?", (str(chat_id),)).fetchone()
        if not row:
            return None
        if row[2] <= int(time.time()):
            db.execute("DELETE FROM recent_plans WHERE chat_id = ?", (str(chat_id),))
            return None
    return {"task": json.loads(row[0]), "date": row[1]}


def enrich_calendar_create_from_recent_plan(action: VoiceAction, context: dict | None) -> VoiceAction:
    if action.action != "calendar_create" or not context:
        return action
    args = dict(action.arguments)
    task = context["task"]
    args.setdefault("title", task["title"])
    args.setdefault("location", task.get("location", ""))
    if args.get("start") and not args.get("end"):
        try:
            args["end"] = (parse_moscow(args["start"]) + timedelta(minutes=int(task.get("duration_minutes", 60)))).isoformat()
        except (TypeError, ValueError):
            pass
    return VoiceAction(action=action.action, arguments=args)


def save_recent_event(chat_id: str | int, event: CalendarContextEvent) -> None:
    with connection() as db:
        db.execute(
            "INSERT OR REPLACE INTO recent_events(chat_id, event_json, expires_at) VALUES (?, ?, ?)",
            (str(chat_id), json.dumps(event.model_dump(), ensure_ascii=False), int(time.time()) + PLAN_CONTEXT_TTL_SECONDS),
        )


def recent_event(chat_id: str | int) -> dict | None:
    with connection() as db:
        row = db.execute("SELECT event_json, expires_at FROM recent_events WHERE chat_id = ?", (str(chat_id),)).fetchone()
        if not row:
            return None
        if row[1] <= int(time.time()):
            db.execute("DELETE FROM recent_events WHERE chat_id = ?", (str(chat_id),))
            return None
    return json.loads(row[0])


def save_recent_options(chat_id: str | int, alternatives: list[dict]) -> None:
    if not alternatives:
        return
    with connection() as db:
        db.execute(
            "INSERT OR REPLACE INTO recent_options(chat_id, options_json, expires_at) VALUES (?, ?, ?)",
            (str(chat_id), json.dumps(alternatives, ensure_ascii=False), int(time.time()) + PLAN_CONTEXT_TTL_SECONDS),
        )


def recent_options(chat_id: str | int) -> list[dict]:
    with connection() as db:
        row = db.execute("SELECT options_json, expires_at FROM recent_options WHERE chat_id = ?", (str(chat_id),)).fetchone()
        if not row:
            return []
        if row[1] <= int(time.time()):
            db.execute("DELETE FROM recent_options WHERE chat_id = ?", (str(chat_id),))
            return []
    return json.loads(row[0])


def selected_recent_option(text: str, options: list[dict]) -> dict | None:
    normalized = text.casefold()
    if not re.search(r"\b(выбери|выбираю|беру|ставь|поставь|создай|создать)\b", normalized):
        return None
    match = re.search(r"\b(перв(?:ый|ом)|втор(?:ой|ом)|трет(?:ий|ьем))\s+вариант", normalized)
    if not match or not options:
        return None
    ordinal = 0 if match.group(1).startswith("перв") else 1 if match.group(1).startswith("втор") else 2
    choices = options[0].get("options", [])
    return choices[ordinal] if ordinal < len(choices) else None


def find_unique_calendar_match(query: str, calendar: list[CalendarContextEvent]) -> CalendarContextEvent | None:
    stop_words = {"найди", "найти", "покажи", "событие", "события", "встреча", "встречу", "перенеси", "отмени", "сегодня", "завтра"}
    tokens = [word for word in re.findall(r"[\w-]+", query.lower()) if len(word) > 2 and word not in stop_words]
    if not tokens:
        return None
    matched = [event for event in calendar if all(token in f"{event.title} {event.location}".lower() for token in tokens)]
    return matched[0] if len(matched) == 1 else None


def enrich_calendar_change_from_recent_event(action: VoiceAction, context: dict | None) -> VoiceAction:
    if action.action not in {"calendar_update", "calendar_cancel"} or not context or action.arguments.get("event_id"):
        return action
    args = dict(action.arguments)
    args["event_id"] = context["event_id"]
    return VoiceAction(action=action.action, arguments=args)


def cancellation_requested(text: str) -> bool:
    normalized = re.sub(r"\s+", " ", text.lower()).strip()
    phrases = (
        "отбой",
        "не надо",
        "не нужно",
        "ничего не став",
        "ничего не созда",
        "отменяй создание",
        "не создавай",
    )
    return any(phrase in normalized for phrase in phrases)


def parse_moscow(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=MOSCOW)
    return parsed.astimezone(MOSCOW)


def free_slots(
    day_start: datetime, day_end: datetime, calendar: list[CalendarInterval], buffer_minutes: int
) -> list[tuple[datetime, datetime]]:
    occupied: list[tuple[datetime, datetime]] = []
    buffer = timedelta(minutes=buffer_minutes)
    for item in calendar:
        start, end = parse_moscow(item.start), parse_moscow(item.end)
        # All-day tasks are reminders, not appointments. Google Calendar
        # serializes them as midnight-to-midnight intervals.
        if item.all_day or (
            start.time().isoformat() == "00:00:00"
            and end.time().isoformat() == "00:00:00"
            and end.date() > start.date()
        ):
            continue
        start, end = max(start - buffer, day_start), min(end + buffer, day_end)
        if end > start:
            occupied.append((start, end))
    occupied.sort(key=lambda item: item[0])
    merged: list[list[datetime]] = []
    for start, end in occupied:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    result: list[tuple[datetime, datetime]] = []
    cursor = day_start
    for start, end in merged:
        if start > cursor:
            result.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < day_end:
        result.append((cursor, day_end))
    return result


def is_home_task(task: DayTask) -> bool:
    location = task.location.casefold()
    title = task.title.casefold()
    return any(marker in location or marker in title for marker in ("дом", "дома", "возле дома", "рядом с дом"))


def round_up_to_quarter(value: datetime) -> datetime:
    remainder = value.minute % 15
    if remainder:
        value += timedelta(minutes=15 - remainder)
    return value.replace(second=0, microsecond=0)


def ranked_slot_choices(task: DayTask, slots: list[tuple[datetime, datetime]]) -> list[tuple[int, datetime]]:
    """Return distinct verified slots ordered by practical convenience."""
    duration = timedelta(minutes=task.duration_minutes)
    home_task = is_home_task(task)
    target_hour, target_minute = (18, 30) if home_task else (11, 0)
    choices: list[tuple[tuple[float, ...], int, datetime]] = []
    for index, (start, end) in enumerate(slots):
        latest = end - duration
        if latest < start:
            continue
        target = start.replace(hour=target_hour, minute=target_minute, second=0, microsecond=0)
        candidates = {round_up_to_quarter(start), latest.replace(second=0, microsecond=0)}
        if start <= target <= latest:
            candidates.add(target)
        for candidate in candidates:
            if not start <= candidate <= latest:
                continue
            distance = abs((candidate - target).total_seconds()) / 60
            edge_penalty = 0 if candidate in (start, latest) else 20
            daytime_penalty = 180 if home_task and candidate.hour < 16 else 0
            choices.append(((distance + daytime_penalty, edge_penalty, candidate.timestamp()), index, candidate))
    ranked = sorted(choices, key=lambda choice: choice[0])
    seen, result = set(), []
    for _, index, start in ranked:
        if start not in seen:
            seen.add(start)
            result.append((index, start))
    return result


def choose_slot(task: DayTask, slots: list[tuple[datetime, datetime]]) -> tuple[int, datetime] | None:
    choices = ranked_slot_choices(task, slots)
    return choices[0] if choices else None


def slot_reason(task: DayTask, start: datetime) -> str:
    if is_home_task(task) and start.hour >= 16:
        return "в вечернем окне после запланированных встреч"
    return "в свободном окне без пересечений с календарём"

def unique_tasks(tasks: list[DayTask]) -> list[DayTask]:
    """Discard duplicate task extraction from one voice message."""
    result: list[DayTask] = []
    seen: dict[tuple[str, str], DayTask] = {}
    for task in tasks:
        key = (re.sub(r"\s+", " ", task.title.casefold()).strip(), re.sub(r"\s+", " ", task.location.casefold()).strip())
        existing = seen.get(key)
        if not existing:
            seen[key] = task
            result.append(task)
            continue
        existing.duration_minutes = max(existing.duration_minutes, task.duration_minutes)
        if not existing.start and task.start:
            existing.start = task.start
    return result


def plan_tasks(request: DayPlanRequest) -> dict:
    try:
        day = datetime.fromisoformat(request.date).date()
        work_start_hour, work_start_minute = map(int, request.work_start.split(":"))
        work_end_hour, work_end_minute = map(int, request.work_end.split(":"))
    except ValueError as exc:
        raise ValueError("date and working hours must use ISO formats") from exc
    day_start = datetime(day.year, day.month, day.day, work_start_hour, work_start_minute, tzinfo=MOSCOW)
    day_end = datetime(day.year, day.month, day.day, work_end_hour, work_end_minute, tzinfo=MOSCOW)
    if day_end <= day_start:
        raise ValueError("work_end must be after work_start")

    fixed, flexible = [], []
    for task in unique_tasks(request.tasks):
        if task.start:
            try:
                start = parse_moscow(task.start)
            except ValueError:
                flexible.append(task)
                continue
            finish = start + timedelta(minutes=task.duration_minutes)
            if start.date() == day_start.date() and day_start <= start < day_end and finish <= day_end:
                fixed.append((task, start, finish))
            else:
                flexible.append(task)
        else:
            flexible.append(task)

    occupied = list(request.calendar) + [
        CalendarInterval(start=start.isoformat(), end=finish.isoformat(), location=task.location)
        for task, start, finish in fixed
    ]
    slots = free_slots(day_start, day_end, occupied, request.event_buffer_minutes)
    planned = [
        {
            "title": task.title,
            "start": start.isoformat(),
            "end": finish.isoformat(),
            "location": task.location,
            "fixed": True,
        }
        for task, start, finish in fixed
    ]
    unplanned = []
    alternatives = []
    if len(flexible) == 1 and not fixed:
        task = flexible[0]
        options = []
        for index, start in ranked_slot_choices(task, slots)[:3]:
            finish = start + timedelta(minutes=task.duration_minutes)
            options.append({"title": task.title, "start": start.isoformat(), "end": finish.isoformat(), "location": task.location, "reason": slot_reason(task, start)})
        if options:
            alternatives.append({"title": task.title, "options": options})
    # Grouping equal declared locations avoids needless back-and-forth. It is not
    # a traffic estimate: route durations require a future maps integration.
    tasks = sorted(flexible, key=lambda task: (not bool(task.location.strip()), task.location.casefold(), task.title.casefold()))
    for task in tasks:
        duration = timedelta(minutes=task.duration_minutes)
        choice = choose_slot(task, slots)
        if not choice:
            unplanned.append({"title": task.title, "duration_minutes": task.duration_minutes, "location": task.location})
            continue
        index, start = choice
        end = slots[index][1]
        finish = start + duration
        reason = slot_reason(task, start)
        planned.append(
            {
                "title": task.title,
                "start": start.isoformat(),
                "end": finish.isoformat(),
                "location": task.location,
                "fixed": False,
                "reason": reason,
            }
        )
        replacements = []
        if start > slots[index][0]:
            replacements.append((slots[index][0], start))
        if finish < end:
            replacements.append((finish, end))
        slots[index:index + 1] = replacements
    planned.sort(key=lambda item: item["start"])
    return {
        "date": request.date,
        "planned": planned,
        "unplanned": unplanned,
        "alternatives": alternatives,
        "free_slots": [{"start": start.isoformat(), "end": end.isoformat()} for start, end in slots],
        "route_note": "Задачи с одинаковой указанной локацией сгруппированы; время в пути пока не рассчитывается.",
    }


def voice_instruction(payload: VoiceInterpretRequest) -> str:
    calendar = [item.model_dump() for item in payload.calendar]
    today = datetime.now(MOSCOW).date().isoformat()
    plan_context = recent_plan(payload.chat_id)
    event_context = recent_event(payload.chat_id)
    option_context = recent_options(payload.chat_id)
    recent_context = json.dumps(plan_context, ensure_ascii=False) if plan_context else "none"
    selected_event_context = json.dumps(event_context, ensure_ascii=False) if event_context else "none"
    options_context = json.dumps(option_context, ensure_ascii=False) if option_context else "none"
    return (
        "You are RI Assistant, a careful executive assistant. Interpret the user's "
        "Russian voice transcription and call exactly one tool. Do not create, update, "
        "or cancel a calendar event unless the date, time, and target are unambiguous. "
        "For an uncertain target, use calendar_search or clarify. For multiple tasks, "
        "use day_plan; it proposes a plan and does not create events. For a calendar "
        "change or cancellation without one identified event, use calendar_search with "
        "operation update or cancel. For a task without "
        "a fixed time, use day_task_create. For dictated ideas, use note_save. Do not "
        "invent event identifiers. A recent proposed task may be supplied below. If the user "
        "clearly refers to that task using words such as 'это', 'туда', 'заеду' or says 'нет, "
        "создай на 13:00', preserve its title and location, use its date unless a new one is "
        "stated, and call calendar_create with an end time based on its duration. Do not ask "
        "to repeat the title in that case. A recent selected calendar event may also be supplied. "
        "If the user says 'её', 'его', 'эту встречу', 'перенеси' or 'отмени' and it clearly "
        "refers to that event, use its event_id directly for calendar_update or calendar_cancel. "
        "Recent schedule options may be supplied. If the user clearly chooses a numbered option, "
        "create that exact option without asking to repeat it. Return all user-facing text in Russian. "
        f"Today in {payload.timezone} is {today}. Resolve relative Russian dates such as "
        "'сегодня' and 'завтра' from that date. Calendar start and end values must be "
        "ISO 8601 datetimes with the +03:00 offset. For day_plan, retain each explicitly "
        "stated fixed task time in the task start field and leave start empty only when the "
        "user asks to place it in a free slot. "
        f"Timezone: {payload.timezone}. Calendar context: {json.dumps(calendar, ensure_ascii=False)}. "
        f"Recent proposed task context: {recent_context}. Recent selected calendar event context: {selected_event_context}. "
        f"Recent schedule options: {options_context}. User transcription: {payload.transcript}"
    )


def parse_voice_tool_call(name: str, arguments: str) -> VoiceAction:
    if name not in VOICE_ACTIONS:
        raise ValueError("model requested an unsupported action")
    decoded = json.loads(arguments)
    if not isinstance(decoded, dict):
        raise ValueError("tool arguments must be an object")
    return VoiceAction(action=name, arguments=decoded)


def get_openai_client() -> OpenAI:
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(status_code=503, detail="OpenAI API key is not configured")
    return OpenAI(api_key=api_key)


@app.get("/health")
def health() -> dict[str, str]:
    with connection() as db:
        db.execute("SELECT 1")
    return {"status": "ok"}


@app.post("/v1/edit/begin")
def begin_edit(payload: BeginEdit, x_ri_assistant_key: str | None = Header(default=None)) -> dict[str, str]:
    require_key(x_ri_assistant_key)
    chat_id = str(payload.chat_id)
    with connection() as db:
        db.execute(
            "INSERT OR REPLACE INTO pending_edits(chat_id, event_id, expires_at) VALUES (?, ?, ?)",
            (chat_id, payload.event_id, int(time.time()) + EDIT_TTL_SECONDS),
        )
    return {
        "status": "awaiting_voice",
        "reply": "Скажите голосом, что изменить в событии.",
    }


@app.post("/v1/voice/resolve")
def resolve_voice(payload: ResolveVoice, x_ri_assistant_key: str | None = Header(default=None)) -> dict[str, str | bool | None]:
    require_key(x_ri_assistant_key)
    chat_id = str(payload.chat_id)
    if cancellation_requested(payload.transcript):
        with connection() as db:
            db.execute("DELETE FROM pending_edits WHERE chat_id = ?", (chat_id,))
        return {"intent": "cancel_request", "event_id": None, "requires_update": False}

    now = int(time.time())
    with connection() as db:
        row = db.execute(
            "SELECT event_id, expires_at FROM pending_edits WHERE chat_id = ?", (chat_id,)
        ).fetchone()
        if row and row[1] <= now:
            db.execute("DELETE FROM pending_edits WHERE chat_id = ?", (chat_id,))
            row = None

    if row:
        return {"intent": "update_event", "event_id": row[0], "requires_update": True}
    return {"intent": "create_event", "event_id": None, "requires_update": False}


@app.post("/v1/edit/complete")
def complete_edit(payload: CompleteEdit, x_ri_assistant_key: str | None = Header(default=None)) -> dict[str, Literal["cleared"]]:
    require_key(x_ri_assistant_key)
    chat_id = str(payload.chat_id)
    with connection() as db:
        db.execute(
            "DELETE FROM pending_edits WHERE chat_id = ? AND event_id = ?",
            (chat_id, payload.event_id),
        )
    return {"status": "cleared"}


@app.post("/v1/voice/interpret")
def interpret_voice(payload: VoiceInterpretRequest, x_ri_assistant_key: str | None = Header(default=None)) -> dict:
    require_key(x_ri_assistant_key)
    selected_option = selected_recent_option(payload.transcript, recent_options(payload.chat_id))
    if selected_option:
        return VoiceAction(action="calendar_create", arguments=selected_option).model_dump()
    try:
        response = get_openai_client().responses.create(
            model=RESPONSES_MODEL,
            input=voice_instruction(payload),
            tools=VOICE_TOOLS,
            tool_choice="required",
            parallel_tool_calls=False,
            store=False,
        )
        calls = [item for item in response.output if item.type == "function_call"]
        if len(calls) != 1:
            raise ValueError("model must request exactly one action")
        action = parse_voice_tool_call(calls[0].name, calls[0].arguments)
        if action.action == "calendar_search":
            matched = find_unique_calendar_match(str(action.arguments.get("query", "")), payload.calendar)
            if matched:
                save_recent_event(payload.chat_id, matched)
        action = enrich_calendar_create_from_recent_plan(action, recent_plan(payload.chat_id))
        action = enrich_calendar_change_from_recent_event(action, recent_event(payload.chat_id))
        return action.model_dump()
    except HTTPException:
        raise
    except (OpenAIError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=502, detail="voice interpretation unavailable") from exc


@app.post("/v1/day-plan")
def day_plan(payload: DayPlanRequest, x_ri_assistant_key: str | None = Header(default=None)) -> dict:
    require_key(x_ri_assistant_key)
    try:
        plan = plan_tasks(payload)
        if payload.chat_id is not None and plan["planned"]:
            save_recent_plan(payload.chat_id, payload.date, payload.tasks[0])
            save_recent_options(payload.chat_id, plan["alternatives"])
        return plan
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
