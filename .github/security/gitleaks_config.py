#!/usr/bin/env python3
"""Assemble the secret scan's gitleaks config: the shared one, plus a
repository's own exceptions.

    gitleaks_config.py [--out FILE] [--gitleaks PATH] SHARED [EXCEPTIONS [NAME]]

SHARED is this repository's .github/security/gitleaks.toml, printed as is.
EXCEPTIONS, if given, is the calling repository's
.github/security/gitleaks-exceptions.toml as its default branch has it (the
workflow reads it from there, never from the change under review), and NAME is
that path, for messages. It may hold [[allowlists]] and [[canaries]] entries
and nothing else. Each [[allowlists]] entry is:

- explained: a non-empty `description`;
- scoped: a non-empty `targetRules`, the rule IDs it applies to (gitleaks
  refuses an ID it doesn't know);
- about what a finding looks like, not where it is: `regexes` and/or
  `stopwords`, with an optional `regexTarget` ("secret", the default, "match"
  or "line"). `paths` and `commits` are refused, since they would also hide a
  real secret added in that file or commit later, and so is `condition`, which
  only matters alongside them.

and narrow. With --gitleaks, gitleaks itself scans a set of made-up
credentials twice, with its default rules and with the assembled config;
every one the default rules flag must still be flagged, and every rule an
allowance targets must be one they test (below), or the check can't see
what the allowance hides: the regexes are
tested by the engine that applies them, Go's RE2, which reads some syntax
differently from Python's re (a POSIX class like [[:alnum:]] is one character
class to RE2, and a class followed by literal "]"s to Python). The workflow
always passes it. Before that, as a quicker first pass that can name the entry
at fault, no regex may match the empty string or, read by Python, any of those
credentials in the part of a finding it is tested against, and no stopword may
be shorter than four characters or occur in one of their secrets. Both are a
backstop against an allowance that would let everything through, not a proof
that one is safe; the review it gets on the way to the default branch is.

The made-up credentials are canaries() here, plus any the calling repository
describes for a rule they don't trigger, so that it can write an allowance for
that rule without a change here first. A [[canaries]] entry has:

- `rule`: the rule ID its credentials must trigger;
- `line`: a line of text as the credential would appear in a file, with
  `{secret}` once where its value goes;
- `alphabet` and `length`: what the value is made of, at least
  MIN_ALPHABET distinct characters and MIN_LENGTH to MAX_LENGTH of them.

The values are generated here, not written in the file, so that the file
doesn't trip the scan it configures, and so that they aren't the values the
allowance's author had in mind, which a mistaken regex could miss by
accident: GENERATED of them, seeded so that what passes doesn't change
between runs. The seed is `rule`, `alphabet` and `length`, not `line`, whose
wording the author could vary freely to try seed after seed. gitleaks'
default rules must flag every one of them with `rule`, as part of the
secret it reports and not in other text in the line, or the entry is an error, so that the backstop
doesn't rest on the few they do: a regex on the secret that allows a share p
of the values described passes with chance (1 - p)^GENERATED, about 1 in 170
for p = 1%. They are canaries like the others, and make `rule` a tested one;
other rules their lines trigger aren't, since they may be triggered by fixed
text the author chose.

What they test is only what the entry describes: an allowance for values
outside its alphabet or length, or without a fixed prefix the line gives
them, or for text around the secret other than its line, passes however much of the rule's findings it hides, so the review has
to check that the entry covers the rule's format. Python's first pass tests
the regexes against their secrets and lines (it can't know their match
without gitleaks), and the stopwords against their secrets.

Anything else is an error, printed as a GitHub annotation, and the exit status
is 1. The config goes to FILE, or to standard output; errors always go to
standard output, where GitHub reads annotations, so the workflow passes --out.
Standard library only, Python 3.11+ (tomllib).
"""
import argparse
import json
import os
import random
import re
import string
import subprocess
import sys
import tempfile
import tomllib
import warnings

ENTRY_KEYS = {"description", "targetRules", "regexTarget", "regexes", "stopwords"}
CANARY_KEYS = {"rule", "line", "alphabet", "length"}
PLACEHOLDER = "{secret}"
MIN_ALPHABET = 10  # with MIN_LENGTH, at least 10^8 possible values
MIN_LENGTH, MAX_LENGTH = 8, 256
GENERATED = 512  # a regex allowing 1% of the values described passes about 1 time in 170
REFUSED_KEYS = {
    "paths": "says where a finding is, so it would also hide a real secret added to that file later",
    "commits": "says where a finding is, so it would also hide a real secret in that commit",
    "condition": "only matters alongside paths or commits, which aren't allowed",
}
TARGETS = ("secret", "match", "line")
MIN_STOPWORD = 4


def canaries():
    """(secret, match, line) triples for made-up credentials, the way a rule
    would report them. Generated, not written out, so that this file doesn't
    trip the scan it configures; seeded, so that what passes doesn't change
    between runs."""
    rng = random.Random(20261130)
    alnum = string.ascii_letters + string.digits

    def rand(n, alphabet=alnum):
        return "".join(rng.choice(alphabet) for _ in range(n))

    secrets = {
        "api_key": rand(32),
        "GITHUB_TOKEN": "ghp_" + rand(36),
        "AWS_ACCESS_KEY_ID": "AKIA" + rand(16, string.ascii_uppercase + "234567"),  # base32, as AWS's are
        "AWS_SECRET_ACCESS_KEY": rand(40, alnum + "+/"),
        "OPENAI_API_KEY": "sk-proj-" + rand(48, alnum + "_-"),
        "HF_TOKEN": "hf_" + rand(34, string.ascii_letters),  # letters only, as Hugging Face's are
        "R2_SECRET_ACCESS_KEY": rand(64, string.hexdigits[:16]),
        "password": rand(20, alnum + "!@#%^&*"),
        "client_secret": rand(24) + "2024",
    }
    for name, secret in secrets.items():
        for match in (f'{name} = "{secret}"', f"{name}={secret}", f'"{name}": "{secret}"',
                      f"{name}: {secret}", f"'{name}': '{secret}'"):
            yield {"secret": secret, "match": match, "line": f"    {match},"}


CANARIES = list(canaries())


def bad_string(s):
    """Why s can't be used as a TOML string in the output, or None."""
    if any((ord(c) < 0x20 and c != "\t") or ord(c) == 0x7F for c in s):
        return "contains a control character"
    return None


def check_canary(entry, where):
    """The problems with one [[canaries]] entry, as messages."""
    if not isinstance(entry, dict):
        return [f"{where} isn't a table"]
    errors = [f"{where}: unknown key `{key}` (allowed: {', '.join(sorted(CANARY_KEYS))})"
              for key in sorted(entry) if key not in CANARY_KEYS]
    for key in ("rule", "line", "alphabet"):
        value = entry.get(key)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{where}: `{key}` is required, a non-empty string")
        elif why := bad_string(value):
            errors.append(f"{where}: `{key}` {why}")
    line, alphabet, length = entry.get("line"), entry.get("alphabet"), entry.get("length")
    if isinstance(line, str) and line.count(PLACEHOLDER) != 1:
        errors.append(f"{where}: `line` must have {PLACEHOLDER} exactly once, where the value goes")
    if isinstance(alphabet, str) and len(set(alphabet)) < MIN_ALPHABET:
        errors.append(f"{where}: `alphabet` needs at least {MIN_ALPHABET} distinct characters, "
                      "so that the values can't be listed")
    if not isinstance(length, int) or isinstance(length, bool) or not MIN_LENGTH <= length <= MAX_LENGTH:
        errors.append(f"{where}: `length` must be a whole number from {MIN_LENGTH} to {MAX_LENGTH}")
    return errors


def generated_canaries(entries, name):
    """The made-up credentials described by checked [[canaries]] entries, as
    canaries() gives them, plus the rule each must trigger and where it came
    from; `match` is None, since only gitleaks knows it."""
    out = []
    for i, e in enumerate(entries, 1):
        alphabet = "".join(sorted(set(e["alphabet"])))  # the same values however it's written
        rng = random.Random(f"20261212:{e['rule']}:{alphabet}:{e['length']}")  # not line: see above
        for _ in range(GENERATED):
            secret = "".join(rng.choice(alphabet) for _ in range(e["length"]))
            out.append({"secret": secret, "match": None, "line": e["line"].replace(PLACEHOLDER, secret),
                        "rule": e["rule"], "origin": f"{name}, [[canaries]] #{i}"})
    return out


def check_entry(entry, where, canaries=CANARIES):
    """The problems with one [[allowlists]] entry, as messages, tested
    against these made-up credentials."""
    if not isinstance(entry, dict):
        return [f"{where} isn't a table"]
    errors = []
    for key in sorted(entry):
        if key in REFUSED_KEYS:
            errors.append(f"{where}: `{key}` isn't allowed: it {REFUSED_KEYS[key]}")
        elif key not in ENTRY_KEYS:
            errors.append(f"{where}: unknown key `{key}` (allowed: {', '.join(sorted(ENTRY_KEYS))})")

    def strings(key, required):
        value = entry.get(key, [])
        if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
            errors.append(f"{where}: `{key}` must be a list of non-empty strings")
            return []
        if required and not value:
            errors.append(f"{where}: `{key}` is required")
        for v in value:
            if why := bad_string(v):
                errors.append(f"{where}: a `{key}` entry {why}")
        return value

    description = entry.get("description")
    if not isinstance(description, str) or not description.strip():
        errors.append(f"{where}: `description` is required: say what this allows and why it's harmless")
    elif why := bad_string(description):
        errors.append(f"{where}: `description` {why}")
    strings("targetRules", required=True)
    target = entry.get("regexTarget", "secret")
    if target not in TARGETS:
        errors.append(f"{where}: `regexTarget` must be one of {', '.join(TARGETS)}")
        target = "line"  # test the regexes against the most text
    regexes = strings("regexes", required=False)
    stopwords = strings("stopwords", required=False)
    if not regexes and not stopwords:
        errors.append(f"{where}: needs `regexes` or `stopwords`: what does an allowed finding look like?")

    for rx in regexes:
        try:
            with warnings.catch_warnings():  # e.g. FutureWarning on "[[": RE2 syntax Python reads differently
                warnings.simplefilter("ignore")
                compiled = re.compile(rx)
        except re.error as e:
            errors.append(f"{where}: regex {rx!r} doesn't compile: {e}")
            continue
        if compiled.search(""):
            errors.append(f"{where}: regex {rx!r} matches the empty string, so it allows every finding")
        elif hit := next((c for c in canaries if c[target] is not None and compiled.search(c[target])), None):
            errors.append(f"{where}: regex {rx!r} is too broad: it allows a made-up "
                          f"credential ({target} {hit[target][:12]}...)")
    for word in stopwords:
        if len(word) < MIN_STOPWORD:
            errors.append(f"{where}: stopword {word!r} is shorter than {MIN_STOPWORD} characters")
        elif any(word.lower() in c["secret"].lower() for c in canaries):
            errors.append(f"{where}: stopword {word!r} is too broad: it occurs in a made-up credential")
    return errors


def check_exceptions(doc, name):
    """The problems with a whole exceptions file, parsed, as messages."""
    errors = [f"{name}: `{key}` isn't allowed here: only [[allowlists]] and [[canaries]] entries are"
              for key in sorted(doc) if key not in ("allowlists", "canaries")]
    canaries = doc.get("canaries", [])
    if not isinstance(canaries, list):
        errors.append(f"{name}: `canaries` must be an array of tables, [[canaries]]")
        canaries = []
    canary_errors = [e for i, c in enumerate(canaries, 1) for e in check_canary(c, f"{name}, [[canaries]] #{i}")]
    errors += canary_errors
    tested = CANARIES + (generated_canaries(canaries, name) if not canary_errors else [])
    entries = doc.get("allowlists", [])
    if not isinstance(entries, list):
        return errors + [f"{name}: `allowlists` must be an array of tables, [[allowlists]]"]
    for i, entry in enumerate(entries, 1):
        errors += check_entry(entry, f"{name}, [[allowlists]] #{i}", tested)
    return errors


def exception_canaries(exceptions_text, name):
    """The made-up credentials a checked exceptions file describes."""
    return generated_canaries(tomllib.loads(exceptions_text).get("canaries", []), name)


def toml_entry(entry):
    """One checked entry as TOML. JSON's string escapes are all valid in TOML
    basic strings, and bad_string has refused the characters they'd differ on."""
    def s(v):
        return json.dumps(v, ensure_ascii=False)
    lines = ["[[allowlists]]", f"description = {s(entry['description'])}"]
    for key in ("targetRules", "regexTarget", "regexes", "stopwords"):
        if key in entry:
            value = entry[key]
            lines.append(f"{key} = " + (s(value) if isinstance(value, str) else "[" + ", ".join(map(s, value)) + "]"))
    return "\n".join(lines)


def assemble(shared_text, exceptions_text=None, name="gitleaks-exceptions.toml"):
    """(config text, errors)."""
    try:
        tomllib.loads(shared_text)
    except tomllib.TOMLDecodeError as e:
        return None, [f"the shared config doesn't parse: {e}"]
    if exceptions_text is None:
        return shared_text, []
    try:
        doc = tomllib.loads(exceptions_text)
    except tomllib.TOMLDecodeError as e:
        return None, [f"{name} doesn't parse: {e}"]
    errors = check_exceptions(doc, name)
    if errors:
        return None, errors
    entries = doc.get("allowlists", [])
    out = shared_text.rstrip("\n") + "\n"
    if entries:
        out += f"\n# From {name}, on the default branch.\n\n" + "\n\n".join(map(toml_entry, entries)) + "\n"
    tomllib.loads(out)  # a bug here, not in the input, if this fails
    return out, []


DEFAULT_CONFIG = "[extend]\nuseDefault = true\n"


def gitleaks_errors(config_text, gitleaks="gitleaks", extra=()):
    """The made-up credentials, canaries() and the extra ones from
    generated_canaries(), that gitleaks flags with its default rules but not
    with config_text, as messages; or why the scan couldn't run."""
    lines = [c["line"] for c in CANARIES] + [c["line"] for c in extra]
    origin = [f"line {n}" for n in range(1, len(CANARIES) + 1)] + [c["origin"] for c in extra]
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "src")
        os.mkdir(src)
        with open(os.path.join(src, "canaries.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        def scan(name, text):
            config, report = os.path.join(tmp, f"{name}.toml"), os.path.join(tmp, f"{name}.json")
            with open(config, "w", encoding="utf-8") as f:
                f.write(text)
            # --exit-code 0: findings are expected; any other failure is the config's
            run = subprocess.run([gitleaks, "dir", "--no-banner", "--exit-code", "0", "--config", config,
                                  "--report-format", "json", "--report-path", report, src],
                                 capture_output=True, text=True)
            if run.returncode != 0:
                return None, run.stderr.strip()[-500:]
            with open(report, encoding="utf-8") as f:
                # The secret too: a line can hold two findings of one rule, and
                # a [[canaries]] line fixed text that its rule flags.
                return {(r["StartLine"], r["RuleID"], r["Secret"]) for r in json.load(f)}, None

        default, why = scan("default", DEFAULT_CONFIG)
        if default is None:
            return [f"gitleaks failed with its default rules: {why}"]
        builtin = {n for n, _, _ in default if n <= len(CANARIES)}
        if len(builtin) < len(CANARIES) // 2:
            return [f"gitleaks flags only {len(builtin)} of {len(CANARIES)} made-up credentials with its "
                    "default rules, too few for the check to mean anything; update canaries()"]
        # Each [[canaries]] entry has to describe credentials its rule flags,
        # all of them, so that the backstop doesn't rest on the few it does;
        # with a secret that holds the generated value (a fixed prefix in the
        # line, like ghp_, may be part of it), not with other text in the line.
        errors, groups, secret_on = [], {}, {}
        for n, c in enumerate(extra, len(CANARIES) + 1):
            groups.setdefault((c["origin"], c["rule"]), []).append(n)
            secret_on[n] = c["secret"]
        for (where, rule), ns in groups.items():
            hits = {n for n, r, secret in default if r == rule and n in ns and secret_on[n] in secret}
            if (flagged := len(hits)) < len(ns):
                errors.append(f"{where}: gitleaks' rule {rule!r} flags only {flagged} of the {len(ns)} "
                              "credentials generated from it, and must flag them all; check `rule`, `line`, "
                              "`alphabet` and `length`")
        if errors:
            return errors
        assembled, why = scan("assembled", config_text)
        if assembled is None:
            return [f"gitleaks refused the assembled config: {why}"]
    # An allowance for a rule none of the made-up credentials trigger can't
    # hide one of them, however broad it is, so the comparison below would
    # pass it: the backstop only covers rules it can test. Those are the ones
    # canaries() triggers and the ones [[canaries]] entries name, all of whose
    # values were flagged above; not others a [[canaries]] line happens to
    # trigger, which could be with fixed text its author chose.
    tested = {rule for n, rule, _ in default if n <= len(CANARIES)} | {c["rule"] for c in extra}
    targeted = {r for e in tomllib.loads(config_text).get("allowlists", []) for r in e.get("targetRules", [])}
    errors = [f"no made-up credential triggers rule {rule!r}, so an allowance for it can't be checked; "
              "describe some in a [[canaries]] entry" for rule in sorted(targeted - tested)]
    return errors + [f"the allowances let gitleaks miss a made-up credential: {rule} on "
                     f"{origin[n - 1]}, {lines[n - 1].strip()[:20]}..." for n, rule, _ in sorted(default - assembled)]


def annotation(message, name):
    """message as a GitHub ::error annotation. It can quote the exceptions
    file, a pull request's copy among them, so it is escaped as GitHub's
    workflow commands require: a raw newline would start a command of its own."""
    def data(s):
        return s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    if not name:
        return f"::error::{data(message)}"
    prop = data(name).replace(":", "%3A").replace(",", "%2C")
    return f"::error file={prop}::{data(message)}"


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", help="write the config here (default: standard output)")
    parser.add_argument("--gitleaks", help="check the config with this gitleaks binary")
    parser.add_argument("shared")
    parser.add_argument("exceptions", nargs="?")
    parser.add_argument("name", nargs="?", help="the exceptions file's path in the repository, for messages")
    args = parser.parse_args(argv[1:])
    with open(args.shared, encoding="utf-8") as f:
        shared = f.read()
    exceptions = None
    if args.exceptions:
        with open(args.exceptions, encoding="utf-8") as f:
            exceptions = f.read()
    name = args.name or args.exceptions or ""
    out, errors = assemble(shared, exceptions, name)
    if not errors and args.gitleaks:
        extra = exception_canaries(exceptions, name) if exceptions is not None else []
        errors = gitleaks_errors(out, args.gitleaks, extra)
    for e in errors:
        print(annotation(e, name))
    if errors:
        return 1
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(out)
    else:
        sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
