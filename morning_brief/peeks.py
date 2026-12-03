"""One-line previews shown on the window titles, and the items in the ribbon. Pure functions, no I/O.

Text is returned raw (never HTML-escaped): escaping is the template's job. Every string is capped.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime

from .config import TZ

LIMIT = 60


@dataclass(frozen=True)
class Peek:
    text: str
    attention: str | None = None


def _s(value) -> str:
    return "" if value is None else str(value)


def cap(text: str, limit: int = LIMIT) -> str:
    text = " ".join(_s(text).split())
    text = "".join(c for c in text if unicodedata.category(c) != "Cc").strip()
    if limit <= 0:
        return ""
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _count(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def _peek(text: str, attention: str | None = None) -> Peek:
    return Peek(cap(text), attention)


def plain(text: str = "") -> Peek:
    return _peek(text)


_CLOCK = re.compile(r"^(?:(\d+):)?(\d+):(\d{2})$")


def _minutes(duration) -> str:
    """The app formats durations as M:SS (H:MM:SS also parses); show whole minutes. Other text passes through."""
    text = _s(duration).strip()
    found = _CLOCK.match(text)
    if not found:
        return text
    hours, minutes, seconds = int(found.group(1) or 0), int(found.group(2)), int(found.group(3))
    total = hours * 3600 + minutes * 60 + seconds
    return f"{max(round(total / 60), 1) if total else 0} min"


def _episode_parts(today: dict) -> tuple[str, str] | None:
    """(duration, stories) for the day's episode; duration is empty when unknown."""
    episode = today.get("episode")
    if not episode:
        return None
    return _minutes(episode.get("duration")), _count(len(episode.get("segments") or []), "story", "stories")


def today_peek(today: dict) -> Peek:
    state = today.get("state")
    if state == "ready":
        parts = _episode_parts(today)
        text = " · ".join(p for p in parts if p) if parts else "ready"
        return _peek(text, "regen failed" if today.get("error") else None)
    if state == "generating":
        return _peek(f"{_s(today.get('stage_label')) or 'Starting'}… {today.get('minutes') or 0} min", "generating")
    if state == "failed":
        return _peek("generation failed", "failed")
    if state == "missed":
        return _peek("no brief today", "missed")
    if state == "waiting":
        if today.get("worker"):
            return _peek(f"ready by {_s(today.get('ready_by'))}")
        return _peek(f"generates at {_s(today.get('run_at'))}")
    return _peek("off")


def _countdown(nc: dict) -> str | None:
    items = nc.get("countdowns") or []
    if not items:
        return None
    first = items[0]
    return f"{_s(first.get('label'))} {_s(first.get('in'))}".strip()


def notes_peek(nc: dict) -> Peek:
    parts = []
    if nc.get("notes"):
        parts.append(_count(len(nc["notes"]), "note"))
    countdown = _countdown(nc)
    if countdown:
        parts.append(countdown)
    return _peek(" · ".join(parts) or "nothing pending")


def house_peek(hs: dict) -> Peek:
    memos = len(hs.get("pending_memos") or [])
    if memos:
        return _peek(f"{_count(memos, 'memo')} to approve", "approve")
    last = hs.get("last")
    if last:
        return _peek(f"last episode {_s(last.get('date'))}".strip())
    return _peek("no episode yet")


def deep_peek(dd: dict) -> Peek:
    ready, queued = len(dd.get("ready") or []), len(dd.get("queued") or [])
    working, failed = len(dd.get("in_progress") or []), len(dd.get("failed") or [])
    parts = [f"{n} {word}" for n, word in ((ready, "ready"), (queued, "queued"), (working, "researching")) if n]
    if failed:
        parts.append(f"{failed} failed")
    attention = "failed" if failed else "ready" if ready else None
    return _peek(" · ".join(parts) or "no topics yet", attention)


def budget_peek(bg: dict) -> Peek:
    episodes = bg.get("episodes") or []
    return _peek((_s(episodes[0].get("headline")) if episodes else "") or "no episodes yet")


def past_peek(count: int) -> Peek:
    return _peek(_count(count, "episode") if count else "none yet")


def ribbon_items(*, today: dict, dd: dict, nc: dict, now: datetime) -> list[str]:
    local = now.astimezone(TZ) if now.tzinfo else now
    items = [f"{local:%a %b} {local.day}".upper()]
    parts = _episode_parts(today) if today.get("state") == "ready" else None
    if parts:
        items.append(" · ".join(p for p in (parts[1], parts[0]) if p))
    ready = dd.get("ready") or []
    if ready:
        items.append(f"Deep dive ready: {_s(ready[0].get('title'))}".strip())
    countdown = _countdown(nc)
    if countdown:
        items.append(countdown)
    return [cap(item) for item in items]
