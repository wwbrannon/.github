<!-- claude-review: project section -->

## The project

You are reviewing a change to **wwbrannon/.github**, a public repository of
shared GitHub Actions: reusable workflows (a security check; Claude pull
request reviews and @claude answers) and the composite actions they are built
from (pinned tool installers, the review engine, a disk-space cleaner). Other
repositories call these by commit SHA and run them **with their own secrets
and tokens**: the Claude review workflows hold an Anthropic credential and a
`pull-requests: write` token, and the security workflow gates merges. So a
bug here is a bug in every caller, and the most expensive kind is one where
nothing fails: the workflows go green, and a secret is reachable, a check
passes that should not, or code runs that nobody pinned.

- **Where the interactions are.** Open the full files the diff touches and the
  ones that consume them: a reusable workflow uses actions, an action runs a
  script beside it or a sibling's (`$GITHUB_ACTION_PATH/../NAME`), the README
  tells callers how to call them, `tests/check.py` enforces the layout rules.
  Most serious bugs here are an input that reaches a shell, a checkout whose
  ref an attacker controls, a path that resolves to the caller's files instead
  of this repository's.
- **Remember where things run.** These files execute in the *caller's*
  repository, with the caller's `GITHUB_TOKEN`, secrets and checkout, for
  events the caller chose (`pull_request`, `issue_comment`, ...). `uses: ./`
  resolves against the caller's workspace. `github.*` is the caller's run;
  `job.workflow_repository` and `job.workflow_sha` are this repository at the
  commit the caller pinned. The local review (`review.sh`, `skill.md`) runs
  on a developer's machine, from a cache shared by all their repositories.
- **Invariants** are in the README and the comments in the workflows, actions
  and scripts, which say why things are the way they are.
- **CI** runs actionlint (with shellcheck over `run:` blocks), shellcheck on
  the action scripts, gitleaks, `tests/check.py` and
  `tests/claude_review_test.py`.
- **The shared prompt is here.** `.github/actions/claude-review/base.md` is
  the part of every caller's review prompt that isn't the caller's own, and
  its Output section is what the engine's JSON schema and the workflows parse.
  A change to it changes every caller's review once they move their pin.

## What to look for, in priority order

### 1. Secrets and tokens

- A secret, token or credential reachable by code the caller didn't choose
  to trust: a fork's PR, a commenter without write access, the change under
  review, Claude (which must get file tools only, no shell, and no token),
  a tool image's code.
- `permissions:` wider than the job needs; `pull_request_target` or
  `workflow_run` combined with checking out PR code; `secrets: inherit` where
  named secrets would do.
- Credentials left on disk (`persist-credentials`), echoed to logs, or passed
  through files other steps can read.

### 2. Script injection and untrusted text

- `${{ github.event.* }}`, `${{ inputs.* }}`, step outputs or other
  attacker-influenced expressions interpolated directly into `run:` instead of
  passed through `env:`.
- Untrusted text (PR titles and bodies, comments, diffs) reaching Claude
  without being marked untrusted, or able to close the tags that mark it, or
  reaching `$GITHUB_OUTPUT`/`$GITHUB_ENV` in a way that can forge another
  output or variable.

### 3. What runs is what was pinned

- Unpinned or mutable references: a third-party action not pinned to a full
  commit SHA with a version comment, a tool not pinned by digest or checksum,
  a moving tag, a branch name.
- Anything that lets the caller's checkout, or the change under review,
  substitute code for this repository's: an action resolved with `uses: ./`
  from the caller's workspace, a script path into the caller's files, a
  `.shared/` checkout whose repository or ref could come out empty or be
  steered.
- Integrity checks that can be bypassed: a checksum fetched beside the
  artifact, `|| true`, the wrong architecture's hash, a signature check
  skipped when cosign is missing.
- A pin pinned in two places, or somewhere Dependabot doesn't look.

### 4. Correctness for callers

- Inputs, outputs and secrets that don't line up between a workflow, the
  actions it uses, and the README's example callers.
- Assumptions about the caller: its default branch name, that it has a file
  (a pins file, review criteria), its runner architecture, its event.
- Shell: unquoted expansions, pipelines that hide failures, exit statuses
  swallowed, behaviour that differs between a local run and CI.
- A check that can't fail: in `tests/check.py`, a regex that matches nothing,
  a rule whose failure path is never reached.

### 5. Claims versus reality

The README is what callers rely on: what a workflow skips, what it can't
touch, what its checks are called, how to pin it. A behaviour change it
doesn't reflect, or a claim the code doesn't back, is a finding.

## What counts as a blocker here

A finding that exposes a secret or token, lets untrusted code run with
them, makes a security check pass that should fail, or breaks every caller.
A change to `base.md`'s Output section that the engine's schema or the
workflows don't match breaks every caller too.
