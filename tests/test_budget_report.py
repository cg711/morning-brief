import copy

import pytest

from morning_brief import budget_report as br

WORDS = " ".join(["word"] * 500)


def snapshot(needed=12.0):
    return {
        "categories": [{"name": "Groceries", "balance": -4.0}, {"name": "Dining Out", "balance": 9.0},
                       {"name": "Fun Money", "balance": 6.0}],
        "transactions": [{"payee": "Corner Market", "category": "Groceries", "amount": -3.2}],
        "recurring": [{"payee": "StreamCo", "category": "Fun Money"}],
        "deficit": {"needed": needed, "negative_to_budget": 8.0, "overspent_no_carryover": 4.0},
    }


def report():
    return {
        "headline": "Groceries ran over",
        "summary": "Spending is up [[u:3.2]] on last week.",
        "changes_since_last": ["Corner Market added [[u:3.2]]."],
        "trends": [{"title": "Dining", "detail": "Down 10%", "category": "Dining Out", "direction": "down"}],
        "over_budget": [{"category": "Groceries", "detail": "Over by [[u:4.0]]."}],
        "cut_backs": [{"target": "Corner Market", "suggestion": "Shop once a week.", "monthly_savings": "[[u:2.0]]"}],
        "deficit_plan": {"needed": "[[u:12.0]]", "moves": [
            {"from": "Dining Out", "amount": "[[u:8.0]]", "why": "Least used."},
            {"from": "Fun Money", "amount": "[[u:4.0]]", "why": "Still has room."}]},
        "recurring_review": [{"payee": "StreamCo", "detail": "Still used?"}],
        "script": WORDS + " and [[u:0.0]] then [[u:-3.2]]",
    }


def test_valid_report_has_no_problems():
    assert br.validate_report(report(), snapshot()) == []


def test_not_an_object():
    assert br.validate_report([], snapshot()) == ["the report must be a JSON object"]


def test_missing_key():
    r = report()
    del r["headline"]
    assert any("headline" in p for p in br.validate_report(r, snapshot()))


def test_dollar_sign_rejected():
    r = report()
    r["summary"] = "Spent $40 on food."
    assert any("$" in p for p in br.validate_report(r, snapshot()))


@pytest.mark.parametrize("text", ["about 40 dollars", "40 bucks", "12.50 Dollars", "40 USD"])
def test_dollars_word_rejected(text):
    r = report()
    r["cut_backs"][0]["suggestion"] = text
    assert br.validate_report(r, snapshot()) != []


def test_unknown_category_rejected():
    r = report()
    r["over_budget"][0]["category"] = "Yachts"
    assert any("Yachts" in p for p in br.validate_report(r, snapshot()))


def test_unknown_payee_rejected():
    r = report()
    r["recurring_review"][0]["payee"] = "Nobody Inc"
    assert any("Nobody Inc" in p for p in br.validate_report(r, snapshot()))


def test_deficit_moves_short_rejected():
    r = report()
    r["deficit_plan"]["moves"] = r["deficit_plan"]["moves"][:1]
    assert any("add up" in p for p in br.validate_report(r, snapshot()))


def test_deficit_needed_must_match_snapshot():
    r = report()
    r["deficit_plan"]["needed"] = "[[u:5.0]]"
    assert any("needed" in p for p in br.validate_report(r, snapshot()))


def test_move_larger_than_balance_rejected():
    r = report()
    r["deficit_plan"]["moves"] = [{"from": "Fun Money", "amount": "[[u:12.0]]", "why": "x"}]
    assert any("Fun Money" in p for p in br.validate_report(r, snapshot()))


def test_move_from_unknown_category_rejected():
    r = report()
    r["deficit_plan"]["moves"][0]["from"] = "Yachts"
    assert any("Yachts" in p for p in br.validate_report(r, snapshot()))


def test_null_plan_required_when_no_deficit():
    assert any("deficit_plan" in p for p in br.validate_report(report(), snapshot(needed=0)))
    r = report()
    r["deficit_plan"] = None
    assert br.validate_report(r, snapshot(needed=0)) == []
    assert any("deficit_plan" in p for p in br.validate_report(r, snapshot()))


@pytest.mark.parametrize("n,ok", [(449, False), (450, True), (750, True), (751, False)])
def test_word_count_bounds(n, ok):
    r = report()
    r["script"] = " ".join(["w"] * n)
    assert (br.validate_report(r, snapshot()) == []) is ok


def test_zero_and_negative_units_accepted():
    r = report()
    r["summary"] = "Net [[u:0.0]] and [[u:-3.2]] and [[u:5]]."
    assert br.validate_report(r, snapshot()) == []


def test_unparseable_unit_token_rejected():
    r = report()
    r["summary"] = "Up [[u:abc]]."
    assert any("[[u:" in p for p in br.validate_report(r, snapshot()))


def test_amount_field_must_be_a_single_token():
    r = report()
    r["cut_backs"][0]["monthly_savings"] = "about 2"
    assert any("monthly_savings" in p for p in br.validate_report(r, snapshot()))


def test_bad_direction_rejected():
    r = report()
    r["trends"][0]["direction"] = "sideways"
    assert any("direction" in p for p in br.validate_report(r, snapshot()))


def test_validation_does_not_mutate():
    r, s = report(), snapshot()
    before = copy.deepcopy((r, s))
    br.validate_report(r, s)
    assert (r, s) == before


def test_to_dollars_display_and_speech():
    assert br.to_dollars("[[u:12.3]]", 37.5, speech=False) == "$461"
    assert br.to_dollars("[[u:12.3]]", 37.5, speech=True) == "461 dollars"
    assert br.to_dollars("[[u:-2]]", 37.5, speech=True) == "minus 75 dollars"
    assert br.to_dollars("[[u:-2]]", 37.5, speech=False) == "-$75"
    assert br.to_dollars("up [[u:100]] today", 37.5, speech=False) == "up $3,750 today"
    assert br.to_dollars("[[u:1]]", 1.0, speech=True) == "1 dollar"


def test_script_text_is_spoken_dollars():
    text = br.script_text({"script": "We spent [[u:2.0]]."}, 10)
    assert text == "We spent 20 dollars."


@pytest.mark.parametrize("text", ["costs [[u:5.0]] units", "about [[u:2]] unit", "[[u:1.5]]units"])
def test_unit_word_after_token_rejected(text):
    r = report()
    r["summary"] = text
    assert any("units" in p for p in br.validate_report(r, snapshot()))


def test_deficit_larger_than_all_balances_needs_only_what_can_be_moved():
    s = snapshot(needed=50.0)              # categories can spare only 9.0 + 6.0 = 15.0
    r = report()
    r["deficit_plan"] = {"needed": "[[u:50.0]]", "moves": [
        {"from": "Dining Out", "amount": "[[u:9.0]]", "why": "x"}, {"from": "Fun Money", "amount": "[[u:6.0]]", "why": "y"}]}
    assert br.validate_report(r, s) == []
    r["deficit_plan"]["moves"] = r["deficit_plan"]["moves"][:1]
    assert any("add up" in p for p in br.validate_report(r, s))
