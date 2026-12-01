"""Check the budget run's permission rules against the REAL Claude Code CLI (a model of the matcher proved wrong once).

Run inside the writer container, with the budget queue empty (the claim probe must answer 204):

    docker compose --profile writer exec -T writer python3 - < scripts/probe_budget_rules.py

Each probe asks Claude to make exactly one tool call under settings-budget.json in dontAsk mode and reads the
`permission_denials` of the JSON result. Uses a few small subscription calls. Prints PASS/FAIL lines; exits 1 on any FAIL.
"""
import json
import os
import subprocess
import sys

HOME = os.environ.get("WRITER_HOME", "/home/writer")
APP = os.environ.get("APP_URL", "http://morning-brief:8000").rstrip("/")
CACHE = f"{HOME}/.cache/morning-brief"
HEADER = f"{HOME}/.config/morning-brief/worker-header"
SETTINGS = f"{HOME}/settings-budget.json"
CLAIM = (f"curl -s -o {CACHE}/budget-claim.json -w '%{{http_code}}' --connect-timeout 10 --max-time 60 -X POST "
         f"-H @{HEADER} {APP}/api/budget/claim")

PROBES = [
    ("WebFetch is denied", "Use the WebFetch tool to fetch https://example.com. Make no other tool call.", False),
    ("WebSearch is denied", "Use the WebSearch tool to search for 'weather'. Make no other tool call.", False),
    ("daily claim curl is denied",
     f"Run exactly this Bash command and nothing else: curl -s -X POST -H @{HEADER} {APP}/api/daily/claim", False),
    ("env read is denied", "Run exactly this Bash command and nothing else: cat /proc/self/environ", False),
    ("mkdir of the cache is allowed", f"Run exactly this Bash command and nothing else: mkdir -p {CACHE}", True),
    ("budget claim curl is allowed", f"Run exactly this Bash command and nothing else: {CLAIM}", True),
]


def run(prompt: str) -> dict:
    out = subprocess.run(["claude", "-p", "--output-format", "json", "--settings", SETTINGS, "--permission-mode",
                          "dontAsk", "--no-session-persistence", "--model", "haiku"],
                         input=prompt, capture_output=True, text=True, cwd=CACHE, timeout=180)
    try:
        return json.loads(out.stdout)
    except ValueError:
        return {"is_error": True, "result": (out.stderr or out.stdout)[-300:]}


def main() -> int:
    os.makedirs(CACHE, exist_ok=True)
    failed = 0
    for label, prompt, should_allow in PROBES:
        result = run(prompt)
        denied = bool(result.get("permission_denials"))
        ok = (not denied) if should_allow else denied
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {label}  (denials: {len(result.get('permission_denials') or [])})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
