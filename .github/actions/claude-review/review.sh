#!/usr/bin/env bash
# The CI Claude review, run locally before pushing, in a fresh session. A
# repository doesn't run this directly: its scripts/review stub reads the
# commit of this repository that origin/main's .github/workflows/claude-review.yml
# pins, fetches that commit, and runs this file from it, so this wrapper and
# the engine beside it move with the Dependabot-moved pin, not by hand.
#
#   scripts/review [HEAD [BASE]]     # defaults: HEAD, origin/main
#   scripts/review --pr N            # an existing PR
#   scripts/review --runs 3 [...]    # 3 independent reviews in parallel
#   scripts/review --print-prompt    # the assembled criteria (for the review-pr skill)
#   scripts/review --print-skill     # the review-pr skill's instructions (skill.md)
#
# It runs claude-review.sh, the engine the PR workflow runs. The engine
# reviews in a throwaway worktree, in a new headless Claude session that has
# none of the calling session's context and none of the repository's own
# settings or hooks, with the criteria from origin/main's
# .github/claude-review/prompt.md (with base.md, if that file is a project
# section). That makes it more independent than the review-pr skill run from
# the session that wrote the change.
#
# The stub passes CLAUDE_REVIEW_PIN, the commit it read, and
# CLAUDE_REVIEW_COMMAND, its own path from the repository root (scripts/review
# when unset; it fills in skill.md's {{review}}), and runs this from a
# checkout of that commit: either the cache entry
# ${XDG_CACHE_HOME:-~/.cache}/wwbrannon-github/<sha> (a symlink to a fetched
# copy, shared by every repository that uses it, since a commit's contents
# never change) or, on a cold cache, a fresh fetch beside it, which this
# installs as the entry. The pin is read from origin/main, like the criteria,
# so a branch can't choose the engine through the workflow's pin (it could
# point it at a commit in a fork of wwbrannon/.github, which GitHub serves by
# SHA from the parent's URL). The stub itself still comes from the checkout,
# so a branch can rewrite it: for someone else's pull request, run main's
# copy, which doesn't need the PR checked out (skill.md tells the review-pr
# skill the same):
#   set -o pipefail; git show refs/remotes/origin/main:scripts/review | bash -s -- --pr N
# pipefail, so a main without the stub fails rather than running nothing. To
# try out a pin bump on the checked-out branch, such as a Dependabot PR, set
# CLAUDE_REVIEW_ENGINE_FROM_WORKTREE=1 (read by the stub). Needs git, jq and claude on PATH (and gh for --pr, pgrep for
# --runs). It runs on the Claude login (or ANTHROPIC_API_KEY) of whoever runs
# it; the engine caps a run at CLAUDE_REVIEW_BUDGET_USD (default 5). The
# engine's other CLAUDE_REVIEW_* variables pass through; see the header of
# claude-review.sh. Stale cache entries (from interrupted installs) are
# removed after a day.
#
# --runs N (1-10, default 1) runs N independent reviews of the same change in
# parallel and prints them one after another. A single review reports a
# sample of what it could find: two runs over the same commit often report
# different findings, so one clean run doesn't mean there is nothing left.
# Each run costs what one review does and has its own budget cap.
set -euo pipefail

self_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
engine="$self_dir/claude-review.sh"
checkout=$(cd "$self_dir/../../.." && pwd -P)
pin=${CLAUDE_REVIEW_PIN:-}
if [[ ! $pin =~ ^[0-9a-f]{40}$ ]]; then
	echo "run this through a repository's scripts/review, which sets CLAUDE_REVIEW_PIN" >&2
	exit 2
fi
# The stub checked out the pin; check that this copy is that commit.
if [[ $(git -C "$checkout" rev-parse HEAD 2>/dev/null) != "$pin" ]]; then
	echo "$checkout isn't wwbrannon/.github@$pin; not using it" >&2
	exit 1
fi

cache_root=${XDG_CACHE_HOME:-$HOME/.cache}/wwbrannon-github
entry="$cache_root/$pin"

entry_ok() {
	[[ -x $entry/.github/actions/claude-review/review.sh ]] \
		&& [[ $(git -C "$entry" rev-parse HEAD 2>/dev/null) == "$pin" ]]
}

# Install without a lock. Each cold run fetches into its own directory, then
# installs it by creating the symlink <pin> -> that directory. Creating a
# symlink is atomic and fails if <pin> already exists, so of runs racing on a
# cold cache (parallel reviews, or several repositories) one wins and the rest
# switch to its copy and discard their own. Nothing another run might be using
# is ever deleted: an invalid entry left by an interrupted install is moved
# aside, not removed in place.
install_self() {
	local name=${checkout##*/}
	# Leftovers older than a day: entries moved aside, and fetch directories of
	# killed runs. A fetch directory that a cache entry links to stays.
	local old link
	for old in "$cache_root"/.stale.* "$cache_root"/.engine.*; do
		[[ -e $old || -L $old ]] || continue
		[[ -n $(find "$old" -maxdepth 0 -mmin +1440) ]] || continue
		for link in "$cache_root"/*; do
			[[ -L $link && $(readlink "$link") == "${old##*/}" ]] && continue 2
		done
		rm -rf "$old"
	done
	# Only the wrappers that predate this one put a real directory here (this
	# one makes symlinks); ln would create the link inside it, so an invalid
	# one is moved aside first.
	if [[ -d $entry && ! -L $entry ]] && ! entry_ok; then
		mv "$entry" "$cache_root/.stale.$$.$RANDOM"
	fi
	local try
	for try in 1 2; do
		# -n: if <pin> is already a symlink to a directory, fail instead of
		# following it and creating the new link inside.
		ln -sn "$name" "$entry" 2>/dev/null && return 0
		if entry_ok; then
			# Another run won. Its copy is the same commit: use it, and drop
			# this one. (Bash has read this whole function, so removing the
			# file it came from is safe.)
			rm -rf "$checkout"
			exec "$entry/.github/actions/claude-review/review.sh" "$@"
		fi
		# A broken or wrong symlink: move it aside and try once more.
		[[ $try == 1 ]] && { mv "$entry" "$cache_root/.stale.$$.$RANDOM" 2>/dev/null || true; }
	done
	echo "couldn't install wwbrannon/.github@$pin at $entry; running from $checkout" >&2
}
# Run from a fresh fetch (the stub's cold path): make it the cache entry. A
# warm run comes through the entry's symlink, which resolves to a fetch
# directory too, so one the entry already links to is left alone.
if [[ ${checkout%/*} == "$(mkdir -p "$cache_root" && cd "$cache_root" && pwd -P)" && ${checkout##*/} == .engine.* ]] \
	&& ! [[ -L $entry && $(readlink "$entry") == "${checkout##*/}" ]]; then
	install_self "$@"
fi

# The skill's instructions, which name the stub by the repository's own path.
if [[ ${1:-} == --print-skill ]]; then
	(($# == 1)) || { echo "--print-skill takes no other arguments" >&2; exit 2; }
	stub=${CLAUDE_REVIEW_COMMAND:-scripts/review}
	[[ $stub =~ ^[A-Za-z0-9._/-]+$ ]] || { echo "unexpected CLAUDE_REVIEW_COMMAND '$stub'" >&2; exit 2; }
	sed "s#{{review}}#$stub#g" "$self_dir/skill.md"
	exit 0
fi

# Printing the criteria needs neither: it doesn't start Claude.
tools=(git jq claude)
[[ ${1:-} != --print-prompt ]] || tools=(git)
for tool in "${tools[@]}"; do
	command -v "$tool" >/dev/null || { echo "needs $tool on PATH" >&2; exit 1; }
done

runs=1
args=()
while (($#)); do
	case $1 in
	--runs) runs=${2:-}; shift 2 || { echo "--runs needs a number" >&2; exit 2; } ;;
	--runs=*) runs=${1#--runs=}; shift ;;
	*) args+=("$1"); shift ;;
	esac
done
if [[ ! $runs =~ ^([1-9]|10)$ ]]; then
	echo "--runs takes a number from 1 to 10, not '$runs'" >&2
	exit 2
fi
set -- ${args[@]+"${args[@]}"}

if ((runs == 1)); then
	exec "$engine" "$@"
fi

# Several runs: fetch here what the engine would (the default branch, and a
# PR's refs), once, then run the engine offline, so parallel runs don't race
# on the same refs.
[[ ${1:-} != --print-prompt ]] || { echo "--runs doesn't combine with --print-prompt" >&2; exit 2; }
for var in CLAUDE_REVIEW_OUT CLAUDE_REVIEW_INLINE CLAUDE_REVIEW_REQUEST; do
	[[ -z ${!var:-} ]] || { echo "--runs doesn't combine with $var" >&2; exit 2; }
done
command -v pgrep >/dev/null || { echo "--runs needs pgrep on PATH (to stop the runs on Ctrl-C)" >&2; exit 1; }
default_branch=${CLAUDE_REVIEW_DEFAULT_BRANCH:-}
if [[ -z $default_branch ]]; then
	default_branch=$(git symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null || true)
	default_branch=${default_branch#origin/}
	default_branch=${default_branch:-main}
fi
git fetch -q origin "$default_branch"
if [[ ${1:-} == --pr ]]; then
	command -v gh >/dev/null || { echo "--pr needs gh on PATH" >&2; exit 1; }
	base=$(gh pr view "${2:?usage: --pr NUMBER}" --json baseRefName -q .baseRefName)
	git fetch -q origin "$base" "pull/$2/head"
fi
export CLAUDE_REVIEW_OFFLINE=1
tmp_root=${CLAUDE_JOB_DIR:+$CLAUDE_JOB_DIR/tmp}
out=$(mktemp -d "${tmp_root:-${TMPDIR:-/tmp}}/review-runs.XXXXXX")
trap 'rm -rf "$out"' EXIT

# Print every run's output: progress and cost on stderr, then the reviews.
# A run stopped by an interrupt has none; the others are kept.
report() {
	local i
	for ((i = 1; i <= runs; i++)); do
		sed "s/^/[run $i] /" "$out/$i.err" >&2
	done
	echo "# $runs independent reviews of the same change"
	echo
	echo "Each run reports its own sample of findings. Read them all; a finding in"
	echo "more than one run appears in each."
	for ((i = 1; i <= runs; i++)); do
		printf '\n---\n\n**Run %d of %d**\n\n' "$i" "$runs"
		if [[ -s $out/$i.md ]]; then cat "$out/$i.md"; else echo "(no review: interrupted or failed)"; fi
	done
}

# Background jobs of a script ignore SIGINT, so Ctrl-C alone would leave the
# runs going (and spending). On INT or TERM, stop every run still going (the
# shell's own job list, so a run that has finished and been reaped is never
# signalled, and one started just as the signal came is) and everything it
# started (its claude process), children first. Nothing else is signalled:
# not the process group, which can include whatever launched this script.
# shellcheck disable=SC2329  # called from the traps
kill_tree() {
	local child
	for child in $(pgrep -P "$1"); do kill_tree "$child"; done
	kill -TERM "$1" 2>/dev/null || true
}
# shellcheck disable=SC2329  # called from the traps
stop_runs() {
	trap '' INT TERM
	local pid
	for pid in $(jobs -p); do kill_tree "$pid"; done
	wait
	report
	exit "$1"
}
trap 'stop_runs 130' INT
trap 'stop_runs 143' TERM
echo "running $runs reviews in parallel" >&2
pids=()
for ((i = 1; i <= runs; i++)); do
	"$engine" "$@" > "$out/$i.md" 2> "$out/$i.err" &
	pids+=($!)
done
status=0
for ((i = 1; i <= runs; i++)); do
	wait "${pids[i - 1]}" || status=1
done
trap - INT TERM
report
exit "$status"
