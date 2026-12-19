#!/usr/bin/env python3
"""The rules that keep these actions and workflows usable from other repositories.

    python3 tests/check.py      # from the repository root

- Every tool pin is an image by tag and digest, named once, with a binary path,
  and used by a workflow here.
- No tool is pinned anywhere else (cosign excepted: it checks the pins'
  signatures, so it can't be one of them).
- Every third-party action is pinned to a full commit SHA.
- An action reaches a sibling only through $GITHUB_ACTION_PATH/../NAME, never
  `uses: ./` (resolved against the caller's checkout, not this repository).
- A reusable workflow runs shared actions only from .shared/, its own checkout
  of this repository at its own commit, and checks that checkout out first.
- The secret scan runs with the shared config, and takes a caller's exceptions
  from its default branch, never from the checkout under review. It scans a
  range only for a pull request, a merge group or a fast-forward push, and the
  whole history otherwise.
- A branch is named by its full ref, refs/remotes/origin/<branch>: a short
  origin/<branch> resolves to a tag of that name first.
"""
import os
import re
import sys

ACTIONS = ".github/actions"
WORKFLOWS = ".github/workflows"
PINS = f"{ACTIONS}/install-tools/Dockerfile"
COSIGN = f"{ACTIONS}/install-cosign/"

failed = 0


def check(name, ok, detail=""):
    global failed
    print(f"    {'ok  ' if ok else 'FAIL'} {name}")
    if not ok:
        failed += 1
        if detail:
            print(f"         {detail}")


def code_lines(text):
    """(line number, line) for each line that isn't a comment."""
    for n, line in enumerate(text.splitlines(), 1):
        if not line.lstrip().startswith("#"):
            yield n, line


actions = sorted(d for d in os.listdir(ACTIONS) if os.path.isfile(f"{ACTIONS}/{d}/action.yml"))
action_files = sorted(f"{ACTIONS}/{d}/{f}" for d in actions for f in os.listdir(f"{ACTIONS}/{d}")
                      if f.endswith((".yml", ".sh")))
workflow_files = sorted(f"{WORKFLOWS}/{f}" for f in os.listdir(WORKFLOWS) if f.endswith(".yml"))
reusable = [f for f in workflow_files if os.path.basename(f).startswith("reusable-")]
text = {f: open(f).read() for f in action_files + workflow_files}

print("  tool pins")
pins, bad = {}, []
path = None
for line in open(PINS):
    line = line.rstrip("\n")
    if line.startswith("# path: "):
        path = line.split()[2]
    elif line.startswith("FROM "):
        m = re.fullmatch(r"FROM \S+:[^@\s]+@sha256:[0-9a-f]{64} AS ([a-z0-9-]+)", line)
        if not m:
            bad.append(line)
        elif m.group(1) in pins:
            bad.append(f"{line} (stage named twice)")
        elif not path:
            bad.append(f"{line} (no # path: above it)")
        else:
            pins[m.group(1)] = path
        path = None
check("every pin is an image by tag and digest, named once, with a path", not bad, "; ".join(bad))

installed = set()
for f in workflow_files:
    for m in re.finditer(r"uses: \./(?:\.shared/)?\.github/actions/install-tools\n(?:.*\n)*?\s+tools: (.+)", text[f]):
        installed.update(m.group(1).split())
check("every tool installed is pinned", installed <= set(pins), ", ".join(sorted(installed - set(pins))))
check("every pin is installed somewhere", set(pins) <= installed, ", ".join(sorted(set(pins) - installed)))

stray = []
for f in action_files + workflow_files:
    if f.startswith(COSIGN):
        continue
    for n, line in code_lines(text[f]):
        if re.search(r"@sha256:[0-9a-f]{64}|releases/download/|sha256sum -c|_SHA256:|_VERSION:", line):
            stray.append(f"{f}:{n}")
check("no tool is pinned outside the pins file (cosign excepted)", not stray, "; ".join(stray))

print("  action references")
# The one exception: this repository's own caller workflows call its reusable
# workflows at @main, so a pull request is reviewed by main's engine rather
# than its own. Only there: a reusable workflow or an action gets this
# repository from .shared/, never by a remote reference.
SELF = "wwbrannon/.github/"
SELF_ALLOWED = {  # by name: any other self-reference, ci.yml's included, fails
    f"{WORKFLOWS}/claude-review.yml": f"{SELF}.github/workflows/reusable-claude-review.yml@main",
    f"{WORKFLOWS}/claude-mention.yml": f"{SELF}.github/workflows/reusable-claude-mention.yml@main",
}
unpinned, self_ref = [], []
for f in action_files + workflow_files:
    for n, line in code_lines(text[f]):
        m = re.search(r"uses: ([^\s#]+)", line)
        if not m or m.group(1).startswith("./"):
            continue
        if m.group(1).lower().startswith(SELF):  # GitHub resolves owner/repo in any case
            if SELF_ALLOWED.get(f) != m.group(1):
                self_ref.append(f"{f}:{n} {m.group(1)}")
        elif not re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", m.group(1)):
            unpinned.append(f"{f}:{n} {m.group(1)}")
check("every third-party action is pinned to a commit SHA", not unpinned, "; ".join(unpinned))
check("this repository refers to itself only from its two review callers, at @main",
      not self_ref, "; ".join(self_ref))
# ...and the security workflow is tested by the change that makes it.
check("ci.yml calls the security workflow locally",
      re.search(r"^    uses: \./\.github/workflows/reusable-security\.yml$", text[f"{WORKFLOWS}/ci.yml"], re.M) is not None)

local_in_action, missing_sibling = [], []
for f in action_files:
    for n, line in code_lines(text[f]):
        if re.search(r"uses: \./", line):
            local_in_action.append(f"{f}:{n}")
        for sib in re.findall(r"\$\{?GITHUB_ACTION_PATH\}?/\.\./([\w-]+)", line):
            if sib not in actions:
                missing_sibling.append(f"{f}:{n} ../{sib}")
check("no action uses another with `uses: ./`", not local_in_action, "; ".join(local_in_action))
check("every sibling an action runs exists", not missing_sibling, "; ".join(missing_sibling))

print("  reusable workflows")
wrong_local, unchecked = [], []
for f in reusable:
    for n, line in code_lines(text[f]):
        m = re.search(r"uses: (\./\S+)", line)
        if m and not re.fullmatch(r"\./\.shared/\.github/actions/([\w-]+)", m.group(1)):
            wrong_local.append(f"{f}:{n} {m.group(1)}")
        elif m and m.group(1).rsplit("/", 1)[1] not in actions:
            wrong_local.append(f"{f}:{n} {m.group(1)} (no such action)")
    jobs = re.split(r"\n  ([a-z0-9_-]+):\n", text[f].split("\njobs:\n", 1)[-1])
    for name, body in zip(jobs[1::2], jobs[2::2]):
        first = body.find("uses: ./.shared/")
        shared = re.search(r"repository: \$\{\{ job\.workflow_repository \}\}\n\s+ref: \$\{\{ job\.workflow_sha \}\}\n\s+path: \.shared\n", body)
        guard = "WORKFLOW_SHA: ${{ job.workflow_sha }}" in body
        if first >= 0 and not (shared and guard and shared.start() < first):
            unchecked.append(f"{f}: {name}")
check("reusable workflows run shared actions only from .shared/", not wrong_local, "; ".join(wrong_local))
check("each job checks out .shared/ at its own commit, guarded, before using it", not unchecked, "; ".join(unchecked))
no_main = [f"{f}:{n}" for f in reusable for n, line in code_lines(text[f])
           if re.search(r"\bref: main\b|origin/main\b", line)]
check("no reusable workflow assumes the default branch is main", not no_main, "; ".join(no_main))

print("  secret scan")
security = text[f"{WORKFLOWS}/reusable-security.yml"]
scan = re.search(r"\n *gitleaks git (.*)", security)
check("gitleaks runs with the assembled config, and ignores gitleaks:allow",
      scan is not None and '--config "$config"' in scan.group(1) and "--ignore-gitleaks-allow" in scan.group(1))
check("the config is assembled from .shared/ and the default branch's exceptions, checked by gitleaks, "
      "and a change to them fails",
      "python3 .shared/.github/security/gitleaks_config.py --gitleaks gitleaks --out \"$config\"" in security
      and "args=(.shared/.github/security/gitleaks.toml)" in security
      and 'base=$(git rev-parse -q --verify "refs/remotes/origin/$DEFAULT_BRANCH^{commit}")' in security
      and 'git show "$base:$exceptions"' in security
      and 'git show "HEAD:$exceptions"' in security  # a change to them is checked, not used
      and re.search(r'if \[ -n "\$changed" \]; then\n.*::error file=\$exceptions::.*\n\s+exit 1\n', security) is not None
      # ...what the change itself does to them, not how they differ from the default branch's tip
      and 'pull_request) change_base=$(git rev-parse -q --verify "HEAD^1^{commit}")' in security
      and 'git diff --quiet "$change_base" HEAD -- "$exceptions"' in security
      and 'git diff --quiet "$base" HEAD' not in security
      # a short name resolves to a tag called origin/<branch> before the branch
      and not re.search(r'(?<![/\w])origin/\$\{?DEFAULT_BRANCH', security.replace(
          '"refs/remotes/origin/$DEFAULT_BRANCH', ""))
      and "exceptions=.github/security/gitleaks-exceptions.toml" in security)

scan_opts = re.search(r"\n *gitleaks git (.*)", security)
check("the scan narrows to a range only for a PR, a merge group or a fast-forward push",
      scan_opts is not None and '--log-opts="$log_opts"' in scan_opts.group(1)
      and "pull_request | merge_group) scan_from=$change_base ;;" in security
      and 'git merge-base --is-ancestor "$before" HEAD' in security
      and re.search(r"else\n\s+log_opts=HEAD\n", security) is not None
      and len(re.findall(r"scan_from=", security)) == 3)  # empty, PR/group, push

print("  review engine")
engine = open(f"{ACTIONS}/claude-review/claude-review.sh").read()
# Linux caps one argument at 128 KiB: what grows with the change goes by file.
check("claude-review.sh gives claude its prompt on stdin, not as an argument",
      '-p  # the prompt comes on stdin' in engine and '< "$work/task.md"' in engine
      and not re.search(r'-p "\$task"', engine))
check("claude-review.sh gives jq the anchors by file, not as an argument",
      engine.count('--rawfile anchors "$anchors_file"') == 2 and "--arg anchors" not in engine)
meta_by_file = [f for f in (f"{WORKFLOWS}/reusable-claude-review.yml", f"{WORKFLOWS}/reusable-claude-mention.yml")
                if "pr-meta-file: ${{ runner.temp }}/pr-meta.txt" not in text[f] or re.search(r"^\s+pr-meta:", text[f], re.M)]
check("the review workflows pass the PR's text as a file, not an environment string",
      not meta_by_file, "; ".join(meta_by_file))
# A body or diff hunk (user text, up to 65,536 characters) in env can pass the
# 128 KiB a string may hold, and then nothing in that step or job can start.
big_env = [f"{f}:{n}" for f in reusable for n, line in code_lines(text[f])
           if re.search(r"^\s+[A-Z_]+: \$\{\{[^}]*(\.body\b|diff_hunk)", line)]
check("no workflow puts a comment, review or PR body, or a diff hunk, in env",
      not big_env, "; ".join(big_env))

short = []
for f in reusable + [f"{ACTIONS}/claude-review/claude-review.sh", f"{ACTIONS}/claude-review/review.sh"]:
    for n, line in code_lines(text[f] if f in text else open(f).read()):
        rest = re.sub(r"refs/(remotes|heads)/origin/", "", line)
        if not re.search(r'>>\s*"?\$\{?GITHUB_(OUTPUT|ENV)', rest):  # an echo there sets a ref; elsewhere
            rest = re.sub(r"""\becho\s+("(?:[^"\\]|\\.)*"|'[^']*')""", "echo", rest)  # it's a message
        if re.search(r"(?<![\w/])origin/(\$|\$\{)", rest):
            short.append(f"{f}:{n}")
check("branches are named by full ref, never a short origin/<branch> a tag can shadow",
      not short, "; ".join(short))

print(f"\n  {len(action_files) + len(workflow_files)} files, {failed} failed")
sys.exit(1 if failed else 0)
