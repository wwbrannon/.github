#!/usr/bin/env python3
"""How the review engine assembles its criteria, and the local wrapper's print modes.

    python3 tests/claude_review_test.py      # from the repository root, in a git checkout

- base.md has one <!-- project section --> line, and the Output section the
  JSON schema in claude-review.sh asks for.
- A prompt.md that starts with the project-section marker goes into base.md
  at that line, without its marker; one that doesn't is used as it is,
  unless it names the marker elsewhere, which fails the run.
- The criteria come from the default branch, not the checked-out revision.
- review.sh refuses to run without the pin, prints skill.md for
  --print-skill with the stub's name filled in, and passes --print-prompt to
  the engine.
Needs only git: nothing here starts Claude.
"""
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACTION = os.path.join(ROOT, ".github/actions/claude-review")
ENGINE = os.path.join(ACTION, "claude-review.sh")
WRAPPER = os.path.join(ACTION, "review.sh")
SECTION_MARKER = "<!-- claude-review: project section -->"
SPLICE = "<!-- project section -->"

failed = 0


def check(name, ok, detail=""):
    global failed
    print(f"    {'ok  ' if ok else 'FAIL'} {name}")
    if not ok:
        failed += 1
        if detail:
            print(f"         {detail}")


def run(cmd, cwd, env=None, **kw):
    full_env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_REVIEW_", "GIT_"))}
    full_env.update(env or {})
    return subprocess.run(cmd, cwd=cwd, env=full_env, capture_output=True, text=True, **kw)


def git(cwd, *args):
    r = run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd)
    if r.returncode:
        sys.exit(f"git {' '.join(args)} failed: {r.stderr}")
    return r.stdout.strip()


base = open(os.path.join(ACTION, "base.md")).read()
print("  base.md")
check("one project-section line", base.splitlines().count(SPLICE) == 1)
def schema_keys(node):
    """Every property name in a JSON schema, nested ones included."""
    keys = set()
    if isinstance(node, dict):
        keys.update(node.get("properties", {}))
        for value in node.values():
            keys |= schema_keys(value)
    elif isinstance(node, list):
        for value in node:
            keys |= schema_keys(value)
    return keys


# The schema claude-review.sh passes to --json-schema, parsed, so a field added
# there is checked too.
m = re.search(r"^schema='(\{.*?^\})'$", open(ENGINE).read(), re.S | re.M)
schema_fields = schema_keys(json.loads(m.group(1))) if m else set()
check("finds the engine's JSON schema", len(schema_fields) >= 10, f"found {sorted(schema_fields)}")
output = base.split("\n## Output\n", 1)[-1]
missing = sorted(f for f in schema_fields if f"**{f}**" not in output)
check("the Output section names every field of the schema", "\n## Output\n" in base and not missing,
      f"missing: {missing}")

with tempfile.TemporaryDirectory() as tmp:
    origin, work = os.path.join(tmp, "origin.git"), os.path.join(tmp, "work")
    git(tmp, "init", "-q", "--bare", "-b", "main", origin)
    git(tmp, "clone", "-q", origin, work)
    os.makedirs(os.path.join(work, ".github/claude-review"))
    prompt = os.path.join(work, ".github/claude-review/prompt.md")
    with open(prompt, "w") as f:
        f.write(f"{SECTION_MARKER}\n\n## The project\n\nYou are reviewing **demo**.\n")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "init")
    git(work, "push", "-q", "origin", "main")
    git(work, "remote", "set-head", "origin", "main")
    # The checked-out revision's copy differs: the engine must not use it.
    git(work, "checkout", "-q", "-b", "change")
    with open(prompt, "w") as f:
        f.write(f"{SECTION_MARKER}\n\n## The project\n\nREWRITTEN BY THE CHANGE\n")
    git(work, "commit", "-q", "-am", "rewrite the criteria")

    print("  claude-review.sh --print-prompt")
    r = run(["bash", ENGINE, "--print-prompt"], work)
    check("exits 0", r.returncode == 0, r.stderr)
    out = r.stdout
    check("uses the default branch's prompt.md, not the checkout's",
          "**demo**" in out and "REWRITTEN" not in out)
    check("puts the section where base.md marks it, without either marker",
          -1 < out.find("## Ground rules") < out.find("## The project") < out.find("## Severity")
          and SECTION_MARKER not in out and SPLICE not in out)
    check("keeps the rest of base.md", out.replace("## The project\n\nYou are reviewing **demo**.\n", "")
          .replace("\n", "") == base.replace(SPLICE, "").replace("\n", ""))

    full = os.path.join(tmp, "full.md")
    with open(full, "w") as f:
        f.write("# A complete prompt\n\nno marker\n")
    r = run(["bash", ENGINE, "--print-prompt"], work, {"CLAUDE_REVIEW_PROMPT": full})
    check("a prompt without the marker is used as it is", r.stdout == "# A complete prompt\n\nno marker\n",
          r.stdout[:200] + r.stderr)
    for name, text in [("below a blank line", f"\n{SECTION_MARKER}\n## The project\n"),
                       ("with a trailing space", f"{SECTION_MARKER} \n## The project\n"),
                       ("with a CR", f"{SECTION_MARKER}\r\n## The project\r\n")]:
        with open(full, "w") as f:
            f.write(text)
        r = run(["bash", ENGINE, "--print-prompt"], work, {"CLAUDE_REVIEW_PROMPT": full})
        check(f"a marker {name} fails the run", r.returncode == 1 and "exact first line" in r.stderr,
              r.stdout[:200] + r.stderr)
    r = run(["bash", ENGINE, "--print-prompt", "HEAD"], work)
    check("--print-prompt takes no other arguments", r.returncode == 2, r.stderr)

    print("  review.sh")
    head = git(ROOT, "rev-parse", "HEAD")
    r = run(["bash", WRAPPER, "--print-skill"], work)
    check("refuses to run without CLAUDE_REVIEW_PIN", r.returncode == 2 and "CLAUDE_REVIEW_PIN" in r.stderr)
    r = run(["bash", WRAPPER, "--print-skill"], work, {"CLAUDE_REVIEW_PIN": "0" * 40})
    check("refuses a pin that isn't its own commit", r.returncode == 1, r.stderr)
    # A cache outside the user's, so the checkout is never taken for a fetch to install.
    env = {"CLAUDE_REVIEW_PIN": head, "XDG_CACHE_HOME": os.path.join(tmp, "cache")}
    r = run(["bash", WRAPPER, "--print-skill"], work, {**env, "CLAUDE_REVIEW_COMMAND": "bin/review"})
    skill = open(os.path.join(ACTION, "skill.md")).read()
    check("--print-skill prints skill.md with the stub's name",
          r.returncode == 0 and r.stdout == skill.replace("{{review}}", "bin/review"), r.stderr)
    check("skill.md has no other placeholder", not re.search(r"\{\{(?!review\}\})", skill))
    r = run(["bash", WRAPPER, "--print-skill"], work, {**env, "CLAUDE_REVIEW_COMMAND": "x;rm -rf /"})
    check("--print-skill refuses an odd stub name", r.returncode == 2)
    r = run(["bash", WRAPPER, "--print-prompt"], work, env)
    check("--print-prompt reaches the engine", r.returncode == 0 and "**demo**" in r.stdout, r.stderr)

print(f"\n  {failed} failed")
sys.exit(1 if failed else 0)
