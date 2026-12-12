#!/usr/bin/env python3
"""Tests for .github/security/gitleaks_config.py and the shared gitleaks config.

    python3 tests/gitleaks_config_test.py      # from the repository root

With gitleaks on PATH (CI installs the pinned one), also scans made-up files
with it: the shared allowances must clear the false positives they were
written for, which the default rules do flag, and none of the made-up
credentials, and an assembled config must load. Without it, those tests are
skipped.

Test data that looks like a finding is built by concatenation, split between
the separator and the value, so that this file doesn't trip the secret scan of
this repository.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import tomllib
import unittest

sys.dont_write_bytecode = True  # no __pycache__ next to the script
SHARED = ".github/security/gitleaks.toml"
spec = importlib.util.spec_from_file_location("gitleaks_config", ".github/security/gitleaks_config.py")
gc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gc)
SHARED_TEXT = open(SHARED, encoding="utf-8").read()

# What the shared allowances are for, as they appear in real files.
FALSE_POSITIVES = [
    "  - tokenizers" + "=0.15.2=py310h320607d_0",
    "  - aws-c-auth" + "=0.7.16=haed3651_8",
    "  - tiktoken" + "=0.8.0=py310h6e8e937_1",
    "        'bibkey': " + "'brownIfYouRise2022',",
    "bibkey=" + "sahaWhyDontPoliticians2023 ",
]


def assemble(exceptions):
    return gc.assemble(SHARED_TEXT, textwrap.dedent(exceptions), "x.toml")


# Not a real Discord ID: made up, and split so this file doesn't trip the scan.
OWN_ID = "41852963" + "0718293046"
DISCORD = """
    [[canaries]]
    rule = "discord-client-id"
    line = 'discord_id: "{secret}"'
    alphabet = "0123456789"
    length = 18

    [[allowlists]]
    description = "the owner's own Discord ID"
    targetRules = ["discord-client-id"]
    regexes = ['^""" + OWN_ID + """$']
"""


def canary(**fields):
    base = {"rule": "discord-client-id", "line": 'discord_id: "{secret}"', "alphabet": "0123456789", "length": 18}
    base.update(fields)
    return {k: v for k, v in base.items() if v is not None}


def entry(**fields):
    base = {"description": "d", "targetRules": ["generic-api-key"], "regexes": ["^foo=bar$"]}
    base.update(fields)
    return {k: v for k, v in base.items() if v is not None}


class Checks(unittest.TestCase):
    def errors(self, e):
        return gc.check_entry(e, "e")

    def test_shared_config_parses_and_passes_its_own_checks(self):
        doc = tomllib.loads(SHARED_TEXT)
        self.assertTrue(doc["extend"]["useDefault"])
        self.assertTrue(doc["allowlists"])
        for i, e in enumerate(doc["allowlists"]):
            self.assertEqual(self.errors(e), [], f"shared allowance #{i + 1}")

    def test_no_exceptions_is_the_shared_config(self):
        self.assertEqual(gc.assemble(SHARED_TEXT), (SHARED_TEXT, []))

    def test_a_good_entry_is_appended(self):
        out, errors = assemble('''
            [[allowlists]]
            description = "keyoxide proofs in a dataset"
            targetRules = ["generic-api-key"]
            regexTarget = "match"
            regexes = ['^keyoxide\\.org:[A-Za-z0-9]+$', "^a\\"b$"]
            stopwords = ["keyoxide"]
        ''')
        self.assertEqual(errors, [])
        doc = tomllib.loads(out)
        self.assertEqual(doc["allowlists"][-1]["regexes"], [r"^keyoxide\.org:[A-Za-z0-9]+$", '^a"b$'])
        self.assertEqual(doc["allowlists"][-1]["stopwords"], ["keyoxide"])
        self.assertEqual(len(doc["allowlists"]), len(tomllib.loads(SHARED_TEXT)["allowlists"]) + 1)

    def test_only_allowlists_at_the_top(self):
        for text in ('[extend]\nuseDefault = false\n',
                     '[[rules]]\nid = "x"\nregex = "y"\n',
                     '[allowlist]\nregexes = ["y"]\n',
                     'title = "mine"\n'):
            out, errors = gc.assemble(SHARED_TEXT, text, "x.toml")
            self.assertIsNone(out, text)
            self.assertTrue(any("only [[allowlists]]" in e for e in errors), (text, errors))
        out, errors = gc.assemble(SHARED_TEXT, 'allowlists = "no"\n', "x.toml")
        self.assertIsNone(out)

    def test_where_is_refused(self):
        for key, value in (("paths", ["data/.*"]), ("commits", ["abc123"]), ("condition", "AND")):
            errors = self.errors(entry(**{key: value}))
            self.assertTrue(any(f"`{key}` isn't allowed" in e for e in errors), errors)

    def test_required_fields(self):
        self.assertTrue(self.errors(entry(description=None)))
        self.assertTrue(self.errors(entry(description="  ")))
        self.assertTrue(self.errors(entry(targetRules=None)))
        self.assertTrue(self.errors(entry(targetRules=[])))
        self.assertTrue(self.errors(entry(regexes=None)))
        self.assertTrue(self.errors(entry(regexes=[""])))
        self.assertTrue(self.errors(entry(regexTarget="file")))
        self.assertTrue(self.errors(entry(unknown=1)))
        self.assertTrue(self.errors("not a table"))

    def test_broad_regexes_are_refused(self):
        for rx in (".*", ".", "x|", "^", "[A-Za-z0-9]{20,}"):
            for target in gc.TARGETS:
                self.assertTrue(self.errors(entry(regexes=[rx], regexTarget=target)), (rx, target))
        for rx in ("(?i)key", "secret"):  # the name of a credential, not its value
            for target in ("match", "line"):
                self.assertTrue(self.errors(entry(regexes=[rx], regexTarget=target)), (rx, target))
        self.assertTrue(self.errors(entry(regexes=["("])))  # doesn't compile

    def test_broad_stopwords_are_refused(self):
        self.assertTrue(self.errors(entry(regexes=None, stopwords=["abc"])))
        self.assertEqual(self.errors(entry(regexes=None, stopwords=["keyoxide"])), [])

    def test_control_characters_are_refused(self):
        self.assertTrue(self.errors(entry(regexes=["^a\x00b$"])))
        self.assertTrue(self.errors(entry(description="a\x7fb")))

    def test_annotations_are_escaped(self):
        out, errors = gc.assemble(SHARED_TEXT, '[[allowlists]]\n"a\\n::warning::x" = 1\n', "x.toml")
        self.assertIsNone(out)
        lines = [gc.annotation(e, "x.toml") for e in errors]
        self.assertTrue(all("\n" not in a and a.startswith("::error file=x.toml::") for a in lines), lines)
        self.assertTrue(any("a%0A::warning::x" in a for a in lines), lines)
        self.assertEqual(gc.annotation("100% done\r\n", "a:b,c"), "::error file=a%3Ab%2Cc::100%25 done%0D%0A")

    def test_canaries_are_stable(self):
        self.assertEqual(gc.CANARIES, list(gc.canaries()))
        self.assertGreater(len(gc.CANARIES), 20)

    def test_a_good_canary_is_accepted_and_left_out_of_the_config(self):
        out, errors = assemble(DISCORD)
        self.assertEqual(errors, [])
        self.assertNotIn("canaries", tomllib.loads(out))
        self.assertNotIn("{secret}", out)

    def test_canary_checks(self):
        def errors(**fields):
            return gc.check_canary(canary(**fields), "c")
        self.assertEqual(errors(), [])
        for key in ("rule", "line", "alphabet", "length"):
            self.assertTrue(errors(**{key: None}), key)
        self.assertTrue(errors(rule=""))
        self.assertTrue(errors(line="discord_id: 123"))  # no placeholder
        self.assertTrue(errors(line="{secret} {secret}"))
        self.assertTrue(errors(line="a\n{secret}"))
        self.assertTrue(errors(alphabet="012345678"))  # 9 distinct
        self.assertTrue(errors(alphabet="0011223344556677"))
        self.assertTrue(errors(length=7))
        self.assertTrue(errors(length=257))
        self.assertTrue(errors(length=True))
        self.assertTrue(errors(length="18"))
        self.assertTrue(errors(extra=1))
        self.assertTrue(gc.check_canary("not a table", "c"))
        out, errs = gc.assemble(SHARED_TEXT, 'canaries = "no"\n', "x.toml")
        self.assertIsNone(out)

    def test_canaries_are_generated_deterministically(self):
        a = gc.generated_canaries([canary()], "x.toml")
        self.assertEqual(a, gc.generated_canaries([canary(alphabet="9876543210")], "x.toml"))
        self.assertEqual(len(a), gc.GENERATED)
        self.assertEqual(len({c["secret"] for c in a}), gc.GENERATED)
        for c in a:
            self.assertRegex(c["secret"], r"^[0-9]{18}$")
            self.assertEqual(c["line"], 'discord_id: "' + c["secret"] + '"')
            self.assertEqual((c["rule"], c["origin"]), ("discord-client-id", "x.toml, [[canaries]] #1"))
        self.assertNotEqual(a, gc.generated_canaries([canary(length=19)], "x.toml"))
        # Rewording the line doesn't give new values to try.
        b = gc.generated_canaries([canary(line='discord_id:  "{secret}" # v2')], "x.toml")
        self.assertEqual([c["secret"] for c in a], [c["secret"] for c in b])

    def test_broad_allowances_are_refused_against_the_repositorys_canaries(self):
        for extra in ("regexes = ['^[0-9]{18}$']", 'regexTarget = "line"\nregexes = [\'discord_id: "\']',
                      'stopwords = ["' + gc.generated_canaries([canary()], "x")[0]["secret"][:6] + '"]'):
            out, errors = assemble(DISCORD.replace("regexes = ['^" + OWN_ID + "$']", extra))
            self.assertIsNone(out, extra)
            self.assertTrue(any("too broad" in e for e in errors), (extra, errors))


@unittest.skipUnless(shutil.which("gitleaks"), "gitleaks isn't on PATH")
class WithGitleaks(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def scan(self, config_text, lines):
        """The findings gitleaks reports for a file of these lines."""
        src = os.path.join(self.dir, "src")
        os.makedirs(src, exist_ok=True)
        with open(os.path.join(src, "file.txt"), "w") as f:
            f.write("\n".join(lines) + "\n")
        config, report = os.path.join(self.dir, "config.toml"), os.path.join(self.dir, "report.json")
        with open(config, "w") as f:
            f.write(config_text)
        run = subprocess.run(["gitleaks", "dir", "--no-banner", "--exit-code", "0", "--config", config,
                              "--report-format", "json", "--report-path", report, src],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)  # 0 with --exit-code 0, unless the config is bad
        with open(report) as f:
            return json.load(f)

    DEFAULT = "[extend]\nuseDefault = true\n"

    def test_shared_allowances_clear_their_false_positives(self):
        self.assertEqual(len(self.scan(self.DEFAULT, FALSE_POSITIVES)), len(FALSE_POSITIVES),
                         "the default rules no longer flag these, so the test proves nothing")
        self.assertEqual(self.scan(SHARED_TEXT, FALSE_POSITIVES), [])

    def test_shared_allowances_hide_no_credential(self):
        lines = [c["line"] for c in gc.CANARIES]
        found = {(f["StartLine"], f["RuleID"]) for f in self.scan(self.DEFAULT, lines)}
        self.assertGreater(len(found), len(lines) // 2)
        self.assertEqual({(f["StartLine"], f["RuleID"]) for f in self.scan(SHARED_TEXT, lines)}, found)

    def test_assembled_config_loads_and_applies(self):
        line = "proof: keyoxide.org:" + "Zq3Xh8Lw2Pv9Tn4Rk7Ym"
        self.assertTrue(self.scan(self.DEFAULT, [line]))
        out, errors = assemble('''
            [[allowlists]]
            description = "keyoxide proofs"
            targetRules = ["generic-api-key"]
            regexTarget = "match"
            regexes = ['keyoxide\\.org:[A-Za-z0-9]+$']
        ''')
        self.assertEqual(errors, [])
        self.assertEqual(self.scan(out, [line]), [])

    def test_shared_config_passes_the_gitleaks_check(self):
        self.assertEqual(gc.gitleaks_errors(SHARED_TEXT), [])

    POSIX = '''
        [[allowlists]]
        description = "RE2 reads this as any alphanumeric secret; Python doesn't"
        targetRules = ["generic-api-key"]
        regexes = ['^[[:alnum:]]+$']
    '''

    def test_gitleaks_check_catches_what_python_reads_differently(self):
        out, errors = assemble(self.POSIX)
        self.assertEqual(errors, [], "Python's check now catches this; the test should find another case")
        errors = gc.gitleaks_errors(out)
        self.assertTrue(errors)
        self.assertTrue(all("let gitleaks miss a made-up credential" in e for e in errors), errors)

    def test_cli_runs_the_gitleaks_check(self):
        exceptions = os.path.join(self.dir, "exceptions.toml")
        with open(exceptions, "w") as f:
            f.write(textwrap.dedent(self.POSIX))
        script = ".github/security/gitleaks_config.py"
        ok = subprocess.run([sys.executable, script, "--gitleaks", "gitleaks", SHARED], capture_output=True, text=True)
        self.assertEqual((ok.returncode, ok.stdout), (0, SHARED_TEXT), ok.stdout)
        bad = subprocess.run([sys.executable, script, "--gitleaks", "gitleaks", SHARED, exceptions, "x.toml"],
                             capture_output=True, text=True)
        self.assertEqual(bad.returncode, 1)
        self.assertIn("::error file=x.toml::the allowances let gitleaks miss", bad.stdout)

    def test_a_rule_no_canary_triggers_is_refused(self):
        out, errors = assemble('''
            [[allowlists]]
            description = "would allow every private key"
            targetRules = ["private-key"]
            regexTarget = "match"
            regexes = ['-----BEGIN']
        ''')
        self.assertEqual(errors, [], "Python's check alone accepts this")
        errors = gc.gitleaks_errors(out)
        self.assertTrue(any("no made-up credential triggers rule 'private-key'" in e for e in errors), errors)

    def check(self, exceptions):
        """What the CLI's check finds, as gitleaks_errors messages."""
        text = textwrap.dedent(exceptions)
        out, errors = gc.assemble(SHARED_TEXT, text, "x.toml")
        self.assertEqual(errors, [])
        return gc.gitleaks_errors(out, extra=gc.exception_canaries(text, "x.toml"))

    def test_a_canary_lets_an_allowance_for_its_rule_through(self):
        self.assertEqual(self.check(DISCORD), [])
        line = 'discord_id: "' + OWN_ID + '"'
        self.assertEqual([f["RuleID"] for f in self.scan(self.DEFAULT, [line])], ["discord-client-id"])
        out, _ = assemble(DISCORD)
        self.assertEqual(self.scan(out, [line]), [])

    def test_without_the_canary_the_rule_is_refused(self):
        errors = self.check(DISCORD[DISCORD.index("[[allowlists]]"):])
        self.assertTrue(any("no made-up credential triggers rule 'discord-client-id'" in e
                            and "[[canaries]]" in e for e in errors), errors)

    def test_a_canary_its_rule_doesnt_flag_is_refused(self):
        for wrong in ("rule = \"discord-client-id\"\n    line = 'discord_id: \"{secret}\"'\n    "
                      "alphabet = \"abcdefghijklmnop\"",  # not digits: the rule wants 18 of them
                      "rule = \"github-pat\"\n    line = 'discord_id: \"{secret}\"'\n    "
                      "alphabet = \"0123456789\""):
            text = DISCORD.replace("rule = \"discord-client-id\"\n    line = 'discord_id: \"{secret}\"'\n    "
                                   "alphabet = \"0123456789\"", wrong)
            self.assertNotEqual(text, DISCORD)
            errors = self.check(text)
            self.assertTrue(any("x.toml, [[canaries]] #1: gitleaks' rule" in e and "flags only 0 of" in e
                                for e in errors), errors)

    def test_a_canary_its_rule_flags_only_some_of_is_refused(self):
        # A non-digit makes the rule miss a value; about 18% of them have none.
        text = DISCORD.replace('alphabet = "0123456789"', 'alphabet = "0123456789a"')
        self.assertNotEqual(text, DISCORD)
        errors = self.check(text)
        self.assertTrue(any("x.toml, [[canaries]] #1: gitleaks' rule" in e and "must flag them all" in e
                            and "flags only 0 " not in e for e in errors), errors)

    def test_a_canary_line_tests_only_its_own_rule(self):
        # A fixed Slack token in the line triggers slack-bot-token on every
        # value, but it's one value the author chose, so that rule isn't tested.
        token = "xoxb-" + "1234567890-1234567890123-" + "AbCdEfGhIjKlMnOpQrStUvWx"
        text = (DISCORD.replace("line = 'discord_id: \"{secret}\"'",
                                "line = 'discord_id: \"{secret}\" slack_token = \"" + token + "\"'")
                .replace('targetRules = ["discord-client-id"]', 'targetRules = ["discord-client-id", "slack-bot-token"]'))
        self.assertEqual(text.count(token), 1)
        self.assertIn("slack-bot-token", [f["RuleID"] for f in self.scan(
            self.DEFAULT, [gc.exception_canaries(textwrap.dedent(text), "x")[0]["line"]])])
        errors = self.check(text)
        self.assertTrue(any("no made-up credential triggers rule 'slack-bot-token'" in e for e in errors), errors)

    # An ID of the rule's own, fixed in a [[canaries]] line, beside the generated value.
    FIXED_ID = "0" + "52963" + "071829304" + "618"

    def test_a_canary_must_trigger_its_rule_with_the_generated_value(self):
        # The fixed ID triggers the rule on every line; the letters never do.
        text = (DISCORD.replace("line = 'discord_id: \"{secret}\"'",
                                "line = 'discord_id: \"" + self.FIXED_ID + "\" {secret}'")
                .replace('alphabet = "0123456789"', 'alphabet = "abcdefghij"')
                .replace("regexes = ['^" + OWN_ID + "$']", "regexes = ['^[1-9][0-9]{17}$']"))
        self.assertEqual(text.count(self.FIXED_ID), 1)
        errors = self.check(text)
        self.assertTrue(any("x.toml, [[canaries]] #1: gitleaks' rule" in e and "flags only 0 of" in e
                            for e in errors), errors)

    def test_a_fixed_prefix_in_the_line_is_part_of_the_secret(self):
        # github-pat reports ghp_ and the value as its secret, which holds it.
        errors = self.check('''
            [[canaries]]
            rule = "github-pat"
            line = 'token = "ghp_{secret}"'
            alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
            length = 36
        ''')
        self.assertEqual(errors, [])

    def test_hiding_the_generated_value_beside_a_fixed_one_is_caught(self):
        # Both IDs are flagged; the allowance (on the match, which Python's
        # pass can't test) hides the generated ones that don't start with 0,
        # and leaves the fixed one, on the same line.
        text = (DISCORD.replace("line = 'discord_id: \"{secret}\"'",
                                "line = 'discord_id: \"" + self.FIXED_ID + "\" discord_id: \"{secret}\"'")
                .replace("regexes = ['^" + OWN_ID + "$']",
                         "regexTarget = \"match\"\nregexes = ['discord_id: \"[1-9]']"))
        self.assertEqual(text.count(self.FIXED_ID), 1)
        errors = self.check(text)
        self.assertTrue(any("let gitleaks miss a made-up credential: discord-client-id on x.toml, [[canaries]] #1"
                            in e for e in errors), errors)

    def test_gitleaks_check_catches_a_broad_allowance_python_misses(self):
        errors = self.check(DISCORD.replace("regexes = ['^" + OWN_ID + "$']",
                                            "regexTarget = \"match\"\nregexes = ['^discord_id']"))
        self.assertTrue(any("let gitleaks miss a made-up credential: discord-client-id on x.toml, [[canaries]] #1"
                            in e for e in errors), errors)

    def test_cli_uses_the_repositorys_canaries(self):
        exceptions = os.path.join(self.dir, "exceptions.toml")
        with open(exceptions, "w") as f:
            f.write(textwrap.dedent(DISCORD))
        run = subprocess.run([sys.executable, ".github/security/gitleaks_config.py", "--gitleaks", "gitleaks",
                              SHARED, exceptions, "x.toml"], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout)
        self.assertIn(OWN_ID, run.stdout)

    def test_unknown_rule_fails_in_gitleaks(self):
        out, errors = assemble('''
            [[allowlists]]
            description = "d"
            targetRules = ["no-such-rule"]
            regexes = ['^foo$']
        ''')
        self.assertEqual(errors, [])
        with self.assertRaises(AssertionError):
            self.scan(out, ["x"])
        self.assertTrue(any("refused the assembled config" in e for e in gc.gitleaks_errors(out)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
