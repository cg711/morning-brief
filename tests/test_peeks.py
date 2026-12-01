from datetime import datetime, timezone

from morning_brief import peeks
from morning_brief.peeks import Peek


def test_cap_cuts_and_collapses():
    assert peeks.cap("a  b\n c", 60) == "a b c"
    out = peeks.cap("x" * 200, 60)
    assert len(out) == 60 and out.endswith("…")


def test_plain():
    assert peeks.plain() == Peek("", None)
    assert peeks.plain("hi") == Peek("hi", None)


def test_today_peek_ready():
    today = {"state": "ready", "episode": {"duration": "11 min", "segments": [{}] * 7}}
    assert peeks.today_peek(today) == Peek("11 min · 7 stories", None)
    one = {"state": "ready", "episode": {"duration": "2 min", "segments": [{}]}}
    assert peeks.today_peek(one).text == "2 min · 1 story"


def test_today_peek_generating_is_attention():
    today = {"state": "generating", "stage_label": "Speaking", "minutes": 3}
    assert peeks.today_peek(today) == Peek("Speaking… 3 min", "generating")


def test_today_peek_failed_and_missed():
    assert peeks.today_peek({"state": "failed"}) == Peek("generation failed", "failed")
    assert peeks.today_peek({"state": "missed"}) == Peek("no brief today", "missed")


def test_today_peek_waiting_and_off():
    assert peeks.today_peek({"state": "waiting", "worker": True, "ready_by": "07:30", "run_at": "07:00"}) \
        == Peek("ready by 07:30", None)
    assert peeks.today_peek({"state": "waiting", "worker": False, "ready_by": "07:30", "run_at": "07:00"}) \
        == Peek("generates at 07:00", None)
    assert peeks.today_peek({"state": "off"}) == Peek("off", None)
    assert peeks.today_peek({}) == Peek("off", None)


def test_notes_peek():
    nc = {"notes": [{}, {}, {}], "countdowns": [{"label": "Birthday", "in": "in 6 days"}]}
    assert peeks.notes_peek(nc) == Peek("3 notes · Birthday in 6 days", None)
    assert peeks.notes_peek({"notes": [{}], "countdowns": []}).text == "1 note"
    assert peeks.notes_peek({"notes": [], "countdowns": [{"label": "Trip", "in": "tomorrow"}]}).text == "Trip tomorrow"
    assert peeks.notes_peek({"notes": [], "countdowns": []}) == Peek("nothing pending", None)
    assert peeks.notes_peek({}) == Peek("nothing pending", None)


def test_house_peek_memos_are_attention():
    assert peeks.house_peek({"pending_memos": [{}, {}]}) == Peek("2 memos to approve", "approve")
    assert peeks.house_peek({"pending_memos": [{}]}) == Peek("1 memo to approve", "approve")
    assert peeks.house_peek({"pending_memos": [], "last": {"date": "2026-12-01"}}) \
        == Peek("last episode 2026-12-01", None)
    assert peeks.house_peek({"pending_memos": [], "last": None}) == Peek("no episode yet", None)
    assert peeks.house_peek({}) == Peek("no episode yet", None)


def test_deep_peek():
    dd = {"ready": [{"title": "A"}], "queued": [{}, {}], "in_progress": [{}], "failed": [], "heard": []}
    assert peeks.deep_peek(dd) == Peek("1 ready · 2 queued · 1 researching", "ready")
    dd["failed"] = [{}]
    assert peeks.deep_peek(dd).attention == "failed"
    assert peeks.deep_peek({"ready": [], "queued": [{}], "in_progress": []}) == Peek("1 queued", None)
    empty = {"ready": [], "queued": [], "in_progress": [], "failed": [], "heard": []}
    assert peeks.deep_peek(empty) == Peek("no topics yet", None)
    assert peeks.deep_peek({}) == Peek("no topics yet", None)


def test_budget_peek():
    long = "w" * 200
    out = peeks.budget_peek({"episodes": [{"headline": long}]})
    assert out.attention is None and len(out.text) == 60 and out.text.endswith("…")
    assert peeks.budget_peek({"episodes": [{"headline": "Spending is down"}]}).text == "Spending is down"
    assert peeks.budget_peek({"episodes": []}) == Peek("no episodes yet", None)
    assert peeks.budget_peek({}) == Peek("no episodes yet", None)


def test_past_peek():
    assert peeks.past_peek(0) == Peek("none yet", None)
    assert peeks.past_peek(1) == Peek("1 episode", None)
    assert peeks.past_peek(10) == Peek("10 episodes", None)


NOW = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)


def test_ribbon_items_order_and_content():
    today = {"state": "ready", "episode": {"duration": "11 min", "segments": [{}] * 7}}
    dd = {"ready": [{"title": "Octopus minds"}, {"title": "Other"}]}
    nc = {"countdowns": [{"label": "Birthday", "in": "in 6 days"}, {"label": "Later", "in": "in 30 days"}]}
    assert peeks.ribbon_items(today=today, dd=dd, nc=nc, now=NOW) == [
        "TUE DEC 1", "7 stories · 11 min", "Deep dive ready: Octopus minds", "Birthday in 6 days"]
    assert peeks.ribbon_items(today={}, dd={}, nc={}, now=NOW) == ["TUE DEC 1"]
    assert peeks.ribbon_items(today={"state": "generating"}, dd={"ready": []}, nc={"countdowns": []}, now=NOW) \
        == ["TUE DEC 1"]


def test_hostile_text_is_capped_and_left_raw():
    title = "<b>x</b>" + "y" * 200
    dd = {"ready": [{"title": title}], "queued": [], "in_progress": []}
    items = peeks.ribbon_items(today={}, dd=dd, nc={}, now=NOW)
    assert items[1].startswith("Deep dive ready: <b>x</b>")
    assert len(items[1]) == 60
    assert peeks.budget_peek({"episodes": [{"headline": "<b>x</b>"}]}).text == "<b>x</b>"


def test_minutes_from_the_apps_real_duration_format():
    ep = lambda d: {"state": "ready", "episode": {"duration": d, "segments": [{}] * 7}}  # noqa: E731
    assert peeks.today_peek(ep("11:23")).text == "11 min · 7 stories"
    assert peeks.today_peek(ep("0:45")).text == "1 min · 7 stories"
    assert peeks.today_peek(ep("75:00")).text == "75 min · 7 stories"
    assert peeks.today_peek(ep("1:05:00")).text == "65 min · 7 stories"
    assert peeks.today_peek(ep("0:00")).text == "0 min · 7 stories"
    assert peeks.today_peek(ep("about ten")).text == "about ten · 7 stories"
    items = peeks.ribbon_items(today=ep("11:23"), dd={}, nc={}, now=NOW)
    assert items[1] == "7 stories · 11 min"
    assert peeks.ribbon_items(today=ep("0:45"), dd={}, nc={}, now=NOW)[1] == "7 stories · 1 min"


def test_ready_with_failed_regenerate_is_attention():
    today = {"state": "ready", "error": "boom", "episode": {"duration": "11:23", "segments": [{}] * 7}}
    assert peeks.today_peek(today) == Peek("11 min · 7 stories", "regen failed")


def test_none_values_never_print_none():
    assert peeks.today_peek({"state": "ready", "episode": {"duration": None, "segments": None}}).text == "0 stories"
    assert peeks.today_peek({"state": "ready", "episode": {"segments": [{}]}}).text == "1 story"
    assert peeks.today_peek({"state": "waiting", "worker": True, "ready_by": None}).text == "ready by"
    assert peeks.today_peek({"state": "generating", "stage_label": None, "minutes": None}) \
        == Peek("Starting… 0 min", "generating")
    assert peeks.notes_peek({"notes": None, "countdowns": [{"label": None, "in": "tomorrow"}]}).text == "tomorrow"
    assert peeks.house_peek({"pending_memos": None, "last": {"date": None}}).text == "last episode"
    assert peeks.budget_peek({"episodes": [{"headline": None}]}).text == "no episodes yet"
    items = peeks.ribbon_items(today={"state": "ready", "episode": {"duration": None, "segments": [{}] * 2}},
                               dd={"ready": [{"title": None}]}, nc={"countdowns": [{"label": None, "in": None}]},
                               now=NOW)
    assert items == ["TUE DEC 1", "2 stories", "Deep dive ready:"]
    assert all("None" not in i for i in items)


def test_cap_strips_control_characters_and_respects_tiny_limits():
    assert peeks.cap("a\x00b\x07c\x1b[0m d\x7f") == "abc[0m d"
    assert peeks.cap(None) == ""
    assert peeks.cap("hello", 0) == ""
    assert peeks.cap("hello", -3) == ""
    assert peeks.cap("hello", 1) == "…"
    assert len(peeks.cap("hello world", 3)) <= 3


def test_cap_boundaries():
    assert peeks.cap("x" * 60) == "x" * 60
    out = peeks.cap("x" * 61)
    assert len(out) == 60 and out == "x" * 59 + "…"


def test_ribbon_date_uses_the_configured_zone():
    late = datetime(2026, 12, 2, 3, 0, tzinfo=timezone.utc)  # still Dec 1 evening in the default zone
    assert peeks.ribbon_items(today={}, dd={}, nc={}, now=late)[0] == "TUE DEC 1"
    naive = datetime(2026, 12, 1, 9, 0)
    assert peeks.ribbon_items(today={}, dd={}, nc={}, now=naive)[0] == "TUE DEC 1"


def test_deep_peek_failed_text():
    assert peeks.deep_peek({"failed": [{}]}) == Peek("1 failed", "failed")
    dd = {"ready": [{}], "queued": [], "in_progress": [], "failed": [{}, {}]}
    assert peeks.deep_peek(dd) == Peek("1 ready · 2 failed", "failed")


def test_ribbon_omits_stories_unless_ready():
    episode = {"duration": "11:23", "segments": [{}] * 7}
    for state in ("generating", "failed", "missed", "waiting", "off"):
        items = peeks.ribbon_items(today={"state": state, "episode": episode}, dd={}, nc={}, now=NOW)
        assert items == ["TUE DEC 1"], state
