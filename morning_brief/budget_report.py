"""The budget report the writer submits: validation against the job's snapshot, and turning its unit amounts back into
dollars. Claude writes every amount as [[u:12.3]] (units = dollars / factor); it never sees the factor."""
from __future__ import annotations

import re

UNIT_RE = re.compile(r"\[\[u:(-?\d+(?:\.\d+)?)\]\]")
_ANY_TOKEN = re.compile(r"\[\[u:[^\]]*\]\]")
_TOKEN_ONLY = re.compile(r"^\s*\[\[u:(-?\d+(?:\.\d+)?)\]\]\s*$")
_UNIT_WORD = re.compile(r"\]\]\s*units?\b", re.I)
_DOLLAR_WORDS = re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:dollars?|bucks?|usd)\b", re.I)
DIRECTIONS = ("up", "down", "flat")
SCRIPT_MIN, SCRIPT_MAX = 450, 750
TOLERANCE = 0.05

_LISTS = {
    "changes_since_last": None,
    "trends": ("title", "detail", "category", "direction"),
    "over_budget": ("category", "detail"),
    "cut_backs": ("target", "suggestion", "monthly_savings"),
    "recurring_review": ("payee", "detail"),
}


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def _amount(value) -> float | None:
    """The number in a field that must be exactly one [[u:x]] token."""
    if not isinstance(value, str):
        return None
    m = _TOKEN_ONLY.match(value)
    return float(m.group(1)) if m else None


def validate_report(report: object, snapshot: dict) -> list[str]:
    if not isinstance(report, dict):
        return ["the report must be a JSON object"]
    problems: list[str] = []
    for key in ("headline", "summary", "script"):
        if not isinstance(report.get(key), str) or not report[key].strip():
            problems.append(f"{key} must be a non-empty string")
    for key, fields in _LISTS.items():
        items = report.get(key)
        if not isinstance(items, list):
            problems.append(f"{key} must be a list")
            continue
        for n, item in enumerate(items):
            if fields is None:
                if not isinstance(item, str):
                    problems.append(f"{key}[{n}] must be a string")
            elif not isinstance(item, dict) or any(not isinstance(item.get(f), str) for f in fields):
                problems.append(f"{key}[{n}] must be an object with string fields {', '.join(fields)}")
    if "deficit_plan" not in report:
        problems.append("deficit_plan is required (null when there is no deficit)")
    if problems:
        return problems

    for text in _strings(report):
        if "$" in text:
            problems.append(f"no $ signs: write amounts as [[u:x]] ({text[:60]!r})")
        if _DOLLAR_WORDS.search(text):
            problems.append(f"no dollar amounts: write amounts as [[u:x]] ({text[:60]!r})")
        if _UNIT_WORD.search(text):
            problems.append(f"don't write the word units after an amount: [[u:x]] is spoken as dollars ({text[:60]!r})")
        for token in _ANY_TOKEN.findall(text):
            if not UNIT_RE.fullmatch(token):
                problems.append(f"bad amount token {token!r}: use [[u:12.3]]")

    categories = {c["name"]: c for c in snapshot.get("categories", [])}
    payees = {t["payee"] for t in snapshot.get("transactions", [])} | {r["payee"] for r in snapshot.get("recurring", [])}
    for n, item in enumerate(report["trends"]):
        if item["direction"] not in DIRECTIONS:
            problems.append(f"trends[{n}].direction must be one of {', '.join(DIRECTIONS)}")
    for item in report["over_budget"]:
        if item["category"] not in categories:
            problems.append(f"over_budget names a category not in the snapshot: {item['category']!r}")
    for n, item in enumerate(report["cut_backs"]):
        if _amount(item["monthly_savings"]) is None:
            problems.append(f"cut_backs[{n}].monthly_savings must be one amount like [[u:4.0]]")
    for item in report["recurring_review"]:
        if item["payee"] not in payees:
            problems.append(f"recurring_review names a payee not in the snapshot: {item['payee']!r}")

    needed = float(snapshot.get("deficit", {}).get("needed", 0) or 0)
    plan = report["deficit_plan"]
    if needed <= 0:
        if plan is not None:
            problems.append("deficit_plan must be null: the snapshot has no deficit")
    elif not isinstance(plan, dict):
        problems.append(f"deficit_plan is required: the snapshot's deficit.needed is {needed}")
    else:
        plan_needed = _amount(plan.get("needed"))
        if plan_needed is None or abs(plan_needed - needed) > TOLERANCE:
            problems.append(f"deficit_plan.needed must be [[u:{needed}]] (the snapshot's deficit.needed)")
        moves = plan.get("moves")
        if not isinstance(moves, list) or not moves:
            problems.append("deficit_plan.moves must be a non-empty list")
        else:
            total = 0.0
            for n, move in enumerate(moves):
                amount = _amount(move.get("amount")) if isinstance(move, dict) else None
                source = move.get("from") if isinstance(move, dict) else None
                if amount is None or amount <= 0 or not isinstance(source, str):
                    problems.append(f"deficit_plan.moves[{n}] needs from (a category) and a positive amount")
                    continue
                total += amount
                if source not in categories:
                    problems.append(f"deficit_plan moves from a category not in the snapshot: {source!r}")
                elif amount > float(categories[source].get("balance", 0)) + TOLERANCE:
                    problems.append(f"deficit_plan moves {amount} from {source!r}, which only has "
                                    f"{categories[source].get('balance', 0)}")
            # a deficit bigger than everything the categories hold can only be covered as far as they go
            spare = sum(max(0.0, float(c.get("balance", 0) or 0)) for c in categories.values())
            required = min(needed, round(spare, 1))
            if total + TOLERANCE < required:
                problems.append(f"deficit_plan.moves add up to {round(total, 1)}, short of the {required} needed "
                                f"(the deficit is {needed}; the categories can spare {round(spare, 1)})")

    words = len(report["script"].split())
    if not SCRIPT_MIN <= words <= SCRIPT_MAX:
        problems.append(f"script must be {SCRIPT_MIN} to {SCRIPT_MAX} words (it has {words})")
    return problems


def _format(units: float, factor: float, speech: bool) -> str:
    dollars = round(units * factor)
    n = f"{abs(dollars):,}"
    if speech:
        word = "dollar" if abs(dollars) == 1 else "dollars"
        return f"{'minus ' if dollars < 0 else ''}{n} {word}"
    return f"{'-' if dollars < 0 else ''}${n}"


def to_dollars(text: str, factor: float, *, speech: bool) -> str:
    return UNIT_RE.sub(lambda m: _format(float(m.group(1)), factor, speech), text)


def script_text(report: dict, factor: float) -> str:
    return to_dollars(report["script"], factor, speech=True)
