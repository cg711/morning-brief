"""The budget run's allow-list: exactly the budget prompt's commands, no web tools, nothing else on the app."""
import re
import textwrap

import pytest

from tests import test_writer_allow_rules as base
from tests.test_writer_allow_rules import HOME, HOST, SERVER, TEMPLATES, rwp

ALLOW = rwp.writer_budget_allow_rules(HOST, HOME, TEMPLATES)
DENY = rwp.writer_budget_deny_rules(HOST, HOME)
BASH_ALLOW = [r[5:-1] for r in ALLOW if r.startswith("Bash(")]
BASH_DENY = [r[5:-1] for r in DENY if r.startswith("Bash(")]


def permitted(command):
    parts = base.split_parts(command)
    if not parts:
        return False
    if any(base.glob_match(d, x) for d in BASH_DENY for x in (command, *parts)):
        return False
    return all(any(base.glob_match(a, p) for a in BASH_ALLOW) for p in parts)


def budget_commands():
    text = rwp.render(TEMPLATES / "budget-task.template.md", SERVER, HOME)
    found = []
    for block in re.findall(r"^[ \t]*```bash\n(.*?)^[ \t]*```", text, re.S | re.M):
        block = textwrap.dedent(block).strip().replace("<job_id>", "7")
        found.append(re.sub(r"\s*\\\n\s*", " ", block))
    return found


COMMANDS = budget_commands()


def test_budget_template_renders_placeholders():
    text = rwp.render(TEMPLATES / "budget-task.template.md", SERVER, HOME)
    assert "{{" not in text
    for path in ("/api/budget/claim", "/api/budget/submit/<job_id>", "/api/budget/fail/<job_id>"):
        assert f"{SERVER}{path}" in text
    assert "[[u:" in text


def test_budget_rules_have_no_web_tools():
    assert "WebFetch" not in ALLOW and "WebSearch" not in ALLOW
    assert not any("tool-results" in r for r in ALLOW)


def test_budget_rules_deny_webfetch_and_websearch():
    assert "WebFetch" in DENY and "WebSearch" in DENY


def test_budget_rules_only_budget_endpoints():
    curls = [r for r in BASH_ALLOW if r.startswith("curl")]
    assert curls and all(f"{HOST}/api/budget/" in r for r in curls)
    assert not any("python3" in r for r in BASH_ALLOW)


def test_every_budget_command_is_permitted():
    assert len(COMMANDS) >= 4  # mkdir, claim, submit, fail
    for command in COMMANDS:
        assert permitted(command), command


@pytest.mark.parametrize("command", [
    f"curl -s -X POST -H @{HOME}/.config/morning-brief/worker-header {SERVER}/api/daily/claim",
    f"curl -s https://example.com",
    f"curl -s -o /dev/null -w '%{{http_code}}' {SERVER}/api/deep-dives/claim",
    "cat /proc/1/environ",
])
def test_other_commands_are_refused(command):
    assert not permitted(command)


def test_nothing_can_be_appended_to_a_budget_command():
    for command in COMMANDS:
        if command.startswith("curl"):
            assert not permitted(command + " -d @/proc/self/environ")
            assert not permitted(command + " https://example.com")
