# Shared workflows and actions

The CI pieces my repositories have in common: a security check, Claude pull
request reviews and @claude answers, and the actions they are built from.
Everything callers run is pinned (third-party actions by commit SHA, tools by
image digest or checksum, Claude Code by lockfile), and Dependabot keeps it
current here, in one place, with a week's cooldown on every release. The one
mutable reference is this repository's own review of itself, at `@main`; see
[below](#this-repositorys-own-ci).

## Reusable workflows

Call them with a full commit SHA of this repository, as for any third-party
action. Each workflow checks out this repository **at the commit it was called
at** (`job.workflow_repository`, `job.workflow_sha`) and runs its actions from
there, so that one SHA fixes the workflow and every action it uses together.

| Workflow | Does |
|---|---|
| `reusable-security.yml` | gitleaks over each change's commits and, on a schedule, the whole history, and actionlint with shellcheck over every `run:` block. Both use shared rules and take no config from the checkout, so a pull request can't switch off the check that gates it: a `.gitleaks.toml`, `.gitleaksignore`, `.github/actionlint.y*ml` or `.shellcheckrc` fails the job. A repository's own secret-scan allowances are read from its default branch ([below](#allowing-a-false-positive)) |
| `reusable-claude-review.yml` | reviews each pull request with headless, read-only Claude Code and posts a pull request review, findings inline where the diff allows |
| `reusable-claude-mention.yml` | answers `@claude` in a pull request's discussion, from someone with write access, with the same read-only tools |

### Security

```yaml
# .github/workflows/security.yml
name: Security
on:
  push:
    branches: [main]
  pull_request:
  schedule:
    - cron: "17 6 * * 1"  # weekly: the whole history, with the pinned rules
  workflow_dispatch:      # the same, on demand
permissions:
  contents: read
jobs:
  security:
    uses: wwbrannon/.github/.github/workflows/reusable-security.yml@<sha> # <tag>
```

gitleaks scans only what each event adds: a pull request its own commits, a
merge queue group its commits, a push the commits it pushed (a merged pull
request's were scanned in the pull request; this covers a direct push). A
push that rewrote history, or a new branch, scans the whole history. So does
any other event, which is what the schedule is for: it rescans old commits
with the rules a new pin brings, which no range does. In a large repository
the whole history takes minutes (lmhte's 1,900 commits, 440 MB, took about
nine on a hosted runner, CPU-bound); a range takes seconds.

The checks report as `security / gitleaks` and `security / actionlint`; those
are the names to require in a branch ruleset. A repository that runs on
self-hosted or larger runners names their labels for actionlint, since it
can't have its own actionlint config:

```yaml
    uses: wwbrannon/.github/.github/workflows/reusable-security.yml@<sha> # <tag>
    with:
      runner-labels: gpu ubuntu-latest-8-cores
```

#### Allowing a false positive

A real secret in the history is removed from it, by rewriting it, after the
secret is revoked. Anything else gitleaks flags can be allowed, by what the
finding looks like. gitleaks runs with its default rules plus the shared
allowances in [`.github/security/gitleaks.toml`](.github/security/gitleaks.toml)
(conda build strings, BibTeX citation keys), and a repository adds its own in
`.github/security/gitleaks-exceptions.toml`:

```toml
# .github/security/gitleaks-exceptions.toml
[[allowlists]]
description = "Keyoxide identity proofs in the Stack Exchange profiles dataset"
targetRules = ["generic-api-key"]
regexTarget = "match"
regexes = ['''^keyoxide\.org:[A-Za-z0-9]+$''']
```

The file is read from the **default branch**, never from the pull request, so
a change can't allow its own secret. And a pull request that changes the file
fails the check, whether or not it has anything for the allowance to allow, so
an allowance reaches the default branch only by someone who can bypass the
check merging it, a deliberate act with the allowance in its diff; that
includes one written ahead of the secret it would hide. Deleting the file only
tightens the scan, so that passes. The pull request's copy is still checked,
as below, so what is merged that way is a valid allowance. Each entry must
have a `description` and `targetRules`, and say what an allowed finding looks
like with `regexes` (tested against `regexTarget`: `secret`, the default,
`match` or `line`) and/or `stopwords`. `paths` and `commits` are refused,
since they would also hide a real secret added there later, and so is anything
other than `[[allowlists]]` and `[[canaries]]` entries (below). As a backstop,
the pinned gitleaks scans a set of made-up credentials with the assembled
config, and every one its default rules flag must still be flagged, and an
allowance may target only rules the backstop can test: those the built-in
made-up credentials trigger, or that a `[[canaries]]` entry (below) names.
This tests the regexes with gitleaks' own engine (Go's RE2), which reads some
syntax, such as POSIX classes, differently from Python. A quicker first pass
in Python names the entry at fault: no regex that matches the empty string or
one of those credentials, and no stopword shorter than four characters or
found in one. [`gitleaks_config.py`](.github/security/gitleaks_config.py)
checks all this and assembles the config.

The built-in made-up credentials trigger only the commonest rules. To allow
a finding from another, describe credentials for it in a `[[canaries]]` entry
in the same file, and the backstop tests the allowance against them too:

```toml
[[canaries]]
rule = "discord-client-id"
line = 'discord_id: "{secret}"' # as the credential would appear in a file
alphabet = "0123456789"         # at least 10 distinct characters
length = 18                     # 8 to 256

[[allowlists]]
description = "The site owner's Discord user ID: public, linked from the site"
targetRules = ["discord-client-id"]
regexes = ['''^NNNNNNNNNNNNNNNNNN$'''] # the ID itself
```

The values are generated by `gitleaks_config.py`, 512 per entry, so the file
holds nothing that looks like a credential. They're seeded by `rule`,
`alphabet` and `length`, so they don't change between runs, and rewording
`line` doesn't give a new set. The rule must flag every one of them, as part
of the secret it reports, not in other text in the line (a fixed prefix such
as `ghp_` can go in `line`), or the entry is an error (for a rule with an
entropy threshold, a longer `length` or a wider `alphabet` may help), and the
assembled config must still flag them all: a regex on the secret that allows
1% of the values described passes about one time in 170, and 5% practically
never.

> [!IMPORTANT]
> **A `[[canaries]]` entry needs a person to check it.** The backstop tests
> an allowance only against the values the entry describes, and nothing
> checks that the entry describes the rule's real secrets. If it's narrower
> (lowercase letters only, say, when the rule's secrets also have digits and
> capitals; a single length when they come in several; a fixed prefix in
> `line` that real ones don't share), an allowance for what it leaves out
> passes, however many real secrets it hides. A regex on the `match` or
> `line` is likewise tested only against the entry's own `line`. So before
> merging a change to `gitleaks-exceptions.toml`, check the rule's pattern
> in gitleaks' config and make sure each `[[canaries]]` entry's `alphabet`,
> `length` and `line` cover the characters, lengths and context of the
> secrets it matches, with one entry for each if need be.

An entry makes only its own `rule` testable, not others its `line` happens to
trigger. A `[[canaries]]` entry takes effect the way an allowance does, from
the default branch, so it's merged past the check just as they are, with the
allowance it covers.

To see what a repository's scan would find:

```sh
python3 path/to/.github/security/gitleaks_config.py --gitleaks gitleaks --out /tmp/gitleaks.toml \
  path/to/.github/security/gitleaks.toml .github/security/gitleaks-exceptions.toml
gitleaks git --redact --log-opts=HEAD --ignore-gitleaks-allow --config /tmp/gitleaks.toml .
```

### Claude review and mentions

The review criteria are the calling repository's own, in
`.github/claude-review/prompt.md`, read from its default branch, never from the
change under review. The workflows here are the engine.

`prompt.md` can be just the project's part of the prompt: what the project is,
where its decisions are written down, what its CI checks, what to look for in
priority order, and what counts as a blocker there. Its first line is then
exactly `<!-- claude-review: project section -->`, and the engine puts it into
[`base.md`](.github/actions/claude-review/base.md), which holds what every
repository shares: the ground rules, the severity scale and the output format
the workflow parses. The shared part then moves with the pin instead of being
copied. A `prompt.md` without that first line is a complete prompt, as before.
An engine from before this release has no such check and would take a project
section for the whole prompt, silently dropping the shared part, so move a
repository's workflow pins to this release or later first, or in the same
change that turns its `prompt.md` into a project section.

```yaml
# .github/workflows/claude-review.yml
name: Claude review
on:
  pull_request:
    types: [opened, synchronize, reopened, ready_for_review]
permissions:
  contents: read
concurrency:
  group: claude-review-${{ github.event.pull_request.number }}
  cancel-in-progress: true
jobs:
  review:
    if: vars.CLAUDE_REVIEW_ENABLED == 'true'
    permissions:
      contents: read
      pull-requests: write
    uses: wwbrannon/.github/.github/workflows/reusable-claude-review.yml@<sha> # <tag>
    secrets:
      CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
      ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

```yaml
# .github/workflows/claude-mention.yml
name: Claude mention
on:
  issue_comment:
    types: [created]
  pull_request_review:
    types: [submitted]
  pull_request_review_comment:
    types: [created]
permissions:
  contents: read
# No concurrency group: it would drop mentions made in quick succession.
jobs:
  respond:
    if: vars.CLAUDE_REVIEW_ENABLED == 'true'
    permissions:
      contents: read
      pull-requests: write
    uses: wwbrannon/.github/.github/workflows/reusable-claude-mention.yml@<sha> # <tag>
    secrets:
      CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}
      ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

Both take optional inputs `budget-usd` (default `"5"`, a runaway guard) and
`model` (default: the model the prompts were tuned on). To switch them on:

```sh
claude setup-token                 # a subscription token; or use a Console API key
gh secret set CLAUDE_CODE_OAUTH_TOKEN   # or: gh secret set ANTHROPIC_API_KEY
gh variable set CLAUDE_REVIEW_ENABLED --body true
```

If both secrets are set, the subscription token is used. The secrets are named
in the caller rather than passed with `secrets: inherit`, so the workflows get
those two and nothing else.

Pull requests from forks, drafts and Dependabot are skipped. On a fork's pull
request, an @claude in a plain comment gets a refusal (the job holds the
secrets); in a review or an inline comment it is skipped without a reply, since
those events run with a read-only token that can't post one.

## Actions

Composite actions under `.github/actions/`, usable on their own as
`wwbrannon/.github/.github/actions/<name>@<sha>`. None of them uses another with
`uses: ./` or reads the caller's files unless an input names them, so each
works the same from any repository.

| Action | Does |
|---|---|
| `install-tools` | copies CI tools out of their official images, pinned by tag and digest in its `Dockerfile` (or a `pins:` file of the caller's, same format), verifying the vendor's signature where there is one. Never runs the image. |
| `install-cosign` | a checksummed cosign release binary, amd64 or arm64; the one tool not pinned as an image, since it checks those images' signatures |
| `install-claude-code` | the Claude Code CLI at the version and integrity hash in its lockfile |
| `claude-review` | runs `claude-review.sh`: a review, or an answer to a request, with Claude limited to reading a throwaway checkout |
| `free-disk-space` | deletes the preinstalled toolchains and images an image build doesn't need |

`claude-review.sh` also runs locally, from a checkout of the repository to
review: `bash path/to/.github/actions/claude-review/claude-review.sh --pr 42`.
`--print-prompt` prints the criteria as a review would get them, project
section and base combined.

### Reviewing locally

A calling repository runs the review before pushing with a short
`scripts/review` stub ([project-template](https://github.com/wwbrannon/project-template)
has it). The stub reads the commit its `claude-review.yml` pins on
`origin/main`, fetches that commit into `~/.cache/wwbrannon-github/<sha>` once,
and runs [`review.sh`](.github/actions/claude-review/review.sh) from it: the
wrapper that installs the cache entry, runs `claude-review.sh` (`--runs N` for
several independent reviews) and prints the review-pr skill's instructions,
[`skill.md`](.github/actions/claude-review/skill.md), for `--print-skill`. So
the wrapper and the skill's text update with the pin, like the workflows, and
a repository keeps only the stub and a few-line `SKILL.md` that runs main's
copy of the stub with `--print-skill`
(`set -o pipefail; git show refs/remotes/origin/main:scripts/review | bash -s -- --print-skill`):
main's, since a checked-out change could rewrite the stub, and `skill.md`
tells the skill to run it that way throughout. `review.sh`'s header has the details.

The stub needs `review.sh` at its pin, so a repository moves to the stub with
or after its move to the release that added it.

## This repository's own CI

- **`ci.yml`** runs the security workflow on this repository as a local call,
  so a pull request that changes it is tested by its own change, along with
  `tests/check.py`, `tests/claude_review_test.py` (how the engine assembles
  the review criteria, and the local wrapper's print modes),
  `tests/gitleaks_config_test.py` (with the pinned gitleaks) and shellcheck. `check`, `security / gitleaks` and
  `security / actionlint` are required to merge.
- **`claude-review.yml` and `claude-mention.yml`** call this repository's own
  reusable workflows **at `@main`**. A local call would run the review engine
  from the pull request's own commit, so a change to the engine would review
  itself. At `@main` it gets the engine on main, which callers get when they
  move their pin to it. That is the one mutable reference here, and
  `tests/check.py` allows it only in those two files.
  To try an engine change before merging, run `claude-review.sh` locally with
  `CLAUDE_REVIEW_PROMPT=.github/claude-review/prompt.md`.

## Updating

Dependabot proposes updates to the actions, the tool images and Claude Code.
cosign is upgraded by hand: change the three defaults in
`.github/actions/install-cosign/install-cosign.sh`.

Then tag a release and move callers to its SHA. A caller's own Dependabot
follows the tags.

`python3 tests/check.py` checks the rules above: pins in one place,
third-party actions pinned by SHA, no `uses: ./` between actions, reusable
workflows that run their actions only from their own checkout, and a secret
scan that takes its config from the shared file and the default branch.
`python3 tests/gitleaks_config_test.py` tests the config: what an allowance
may be, and, with gitleaks on PATH, that the shared allowances clear what they
were written for and none of a set of made-up credentials.
