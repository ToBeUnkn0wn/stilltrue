import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "stilltrue" / "scripts" / "stilltrue.py"
sys.path.insert(0, str(SCRIPT.parent))

import stilltrue as st  # noqa: E402

RETRY = """import time

def backoff(n):
    # exponential
    return 2 ** n

def retry(f):
    return f()
"""


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.addCleanup(self._tmp.cleanup)
        self._cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self._cwd)
        (self.root / "src").mkdir()
        (self.root / "src" / "retry.py").write_text(RETRY)
        self.store = st.Store(self.root)

    def record(self, claim="backoff has no cap", specs=None, **kw):
        specs = specs or [{"type": "file", "path": "src/retry.py", "lines": "3-5"}]
        return st.record_belief(self.store, claim, specs, **kw)

    def verdict(self, belief, **kw):
        return st.verify_belief(self.store, self.store.get(belief["id"]), **kw)


class FileEvidence(Base):
    def test_unchanged_holds(self):
        r = self.verdict(self.record())
        self.assertEqual(r["verdict"], st.HOLDS)

    def test_edit_elsewhere_holds(self):
        b = self.record()
        p = self.root / "src" / "retry.py"
        p.write_text(p.read_text() + "\n# trailing note\n")
        r = self.verdict(b)
        self.assertEqual(r["verdict"], st.HOLDS)
        self.assertIn("intact", r["evidence"][0]["detail"])

    def test_moved_lines_hold(self):
        b = self.record()
        p = self.root / "src" / "retry.py"
        p.write_text("# one\n# two\n" + p.read_text())
        r = self.verdict(b)
        self.assertEqual(r["verdict"], st.HOLDS)
        self.assertIn("5-7", r["evidence"][0]["detail"])

    def test_whitespace_noise_holds(self):
        b = self.record()
        p = self.root / "src" / "retry.py"
        p.write_bytes(p.read_text().replace("\n", "  \r\n").encode())
        self.assertEqual(self.verdict(b)["verdict"], st.HOLDS)

    def test_edit_in_range_is_stale(self):
        b = self.record()
        p = self.root / "src" / "retry.py"
        p.write_text(p.read_text().replace("2 ** n", "min(2 ** n, 30)"))
        r = self.verdict(b)
        self.assertEqual(r["verdict"], st.STALE)
        self.assertEqual(r["evidence"][0]["verdict"], st.CHANGED)

    def test_stale_range_shows_what_changed(self):
        b = self.record()
        p = self.root / "src" / "retry.py"
        p.write_text("# new header\n" + p.read_text().replace("2 ** n", "min(2 ** n, 30)"))
        changes = self.verdict(b)["evidence"][0]["changes"]
        self.assertEqual(changes, ["was: return 2 ** n", "now (line 6): return min(2 ** n, 30)"])
        self.assertIn("now (line 6)", st.render_belief(self.verdict(b)))

    def test_stale_range_with_no_surviving_lines(self):
        b = self.record()
        (self.root / "src" / "retry.py").write_text("a = 1\nb = 2\nc = 3\nd = 4\ne = 5\n")
        changes = self.verdict(b)["evidence"][0]["changes"]
        self.assertIn("none of the recorded lines survive", changes[0])
        self.assertIn("was: def backoff(n):", changes)

    def test_missing_text_shows_closest_line(self):
        b = self.record(specs=[{"type": "contains", "path": "src/retry.py", "text": "return 2 ** n"}])
        p = self.root / "src" / "retry.py"
        p.write_text(p.read_text().replace("2 ** n", "3 ** n"))
        self.assertEqual(self.verdict(b)["evidence"][0]["changes"],
                         ["closest line now (line 5): return 3 ** n"])

    def test_deleted_file_is_stale(self):
        b = self.record()
        (self.root / "src" / "retry.py").unlink()
        r = self.verdict(b)
        self.assertEqual(r["verdict"], st.STALE)
        self.assertEqual(r["evidence"][0]["verdict"], st.MISSING)

    def test_whole_file_any_edit_is_stale(self):
        b = self.record(specs=[{"type": "file", "path": "src/retry.py"}])
        p = self.root / "src" / "retry.py"
        p.write_text(p.read_text() + "# x\n")
        self.assertEqual(self.verdict(b)["verdict"], st.STALE)

    def test_range_out_of_bounds_rejected(self):
        with self.assertRaises(st.StillTrueError):
            self.record(specs=[{"type": "file", "path": "src/retry.py", "lines": "3-500"}])

    def test_evidence_outside_the_project_is_refused(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(outside, ignore_errors=True))
        (outside / "notes.txt").write_text("x\n")
        with self.assertRaisesRegex(st.StillTrueError, "outside the project"):
            self.record(specs=[{"type": "file", "path": str(outside / "notes.txt")}])

    def test_evidence_inside_git_is_refused(self):
        (self.root / ".git").mkdir()
        (self.root / ".git" / "config").write_text("url = https://tok@example.com/r\n")
        with self.assertRaisesRegex(st.StillTrueError, "inside .git"):
            self.record(specs=[{"type": "file", "path": ".git/config"}])

    def test_paths_are_stored_relative(self):
        b = self.record(specs=[{"type": "file", "path": str(self.root / "src" / "retry.py")}])
        self.assertEqual(b["evidence"][0]["path"], "src/retry.py")

    def test_git_note_counts_commits(self):
        def g(*a):
            subprocess.run(["git", "-C", str(self.root), *a], check=True, capture_output=True)
        try:
            g("init", "-q")
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("git not available")
        g("config", "user.email", "t@example.com")
        g("config", "user.name", "t")
        g("add", "-A")
        g("commit", "-qm", "init")
        b = self.record()
        p = self.root / "src" / "retry.py"
        p.write_text(p.read_text().replace("2 ** n", "3 ** n"))
        g("commit", "-qam", "change")
        self.assertIn("1 commit touched it", self.verdict(b)["evidence"][0]["detail"])


class OtherEvidence(Base):
    def test_contains_then_removed(self):
        b = self.record(specs=[{"type": "contains", "path": "src/retry.py", "text": "def backoff"}])
        self.assertEqual(self.verdict(b)["verdict"], st.HOLDS)
        p = self.root / "src" / "retry.py"
        p.write_text(p.read_text().replace("def backoff", "def wait"))
        self.assertEqual(self.verdict(b)["verdict"], st.STALE)

    def test_contains_goes_stale_when_one_of_several_occurrences_changes(self):
        p = self.root / "src" / "calls.py"
        p.write_text("a = find_near(x)\nb = find_near(x)\n")
        b = self.record(specs=[{"type": "contains", "path": "src/calls.py", "text": "find_near(x)"}])
        p.write_text("a = find_near(x)\nb = find_near(x, threshold=0.8)\n")
        r = self.verdict(b)
        self.assertEqual(r["verdict"], st.STALE)
        self.assertIn("occurred 2 times when recorded, 1 now", r["evidence"][0]["detail"])
        st.reaffirm_belief(self.store, b["id"])
        self.assertEqual(self.verdict(b)["verdict"], st.HOLDS)

    def test_absent_then_appears(self):
        b = self.record(specs=[{"type": "absent", "path": "src/retry.py", "text": "jitter"}])
        p = self.root / "src" / "retry.py"
        p.write_text(p.read_text() + "# jitter\n")
        self.assertEqual(self.verdict(b)["verdict"], st.STALE)

    def test_matches_regex(self):
        b = self.record(specs=[{"type": "matches", "path": "src/retry.py", "regex": r"^def \w+\(n\):$"}])
        self.assertEqual(self.verdict(b)["verdict"], st.HOLDS)

    def test_exists_and_missing(self):
        b = self.record(specs=[{"type": "exists", "path": "src"}, {"type": "missing", "path": "config.yaml"}])
        self.assertEqual(self.verdict(b)["verdict"], st.HOLDS)
        (self.root / "config.yaml").write_text("a: 1\n")
        self.assertEqual(self.verdict(b)["verdict"], st.STALE)

    def test_evidence_must_be_true_when_recorded(self):
        for spec in ({"type": "contains", "path": "src/retry.py", "text": "nope"},
                     {"type": "absent", "path": "src/retry.py", "text": "def backoff"},
                     {"type": "exists", "path": "nope"},
                     {"type": "missing", "path": "src"},
                     {"type": "file", "path": "nope.py"}):
            with self.assertRaises(st.StillTrueError, msg=spec):
                self.record(specs=[spec])
        self.assertEqual(self.store.load_all(), [])

    def test_claim_and_evidence_required(self):
        with self.assertRaises(st.StillTrueError):
            st.record_belief(self.store, "  ", [{"type": "exists", "path": "src"}])
        with self.assertRaises(st.StillTrueError):
            st.record_belief(self.store, "a claim", [])

    def test_command_is_not_rerun_by_default(self):
        marker = self.root / "ran.txt"
        cmd = f'{sys.executable} -c "open(\'ran.txt\', \'a\').write(\'x\')"'
        b = self.record(specs=[{"type": "command", "command": cmd}])
        self.assertEqual(marker.read_text(), "x")
        r = self.verdict(b)
        self.assertEqual(marker.read_text(), "x")
        self.assertEqual(r["evidence"][0]["verdict"], st.SKIPPED)
        self.assertEqual(r["verdict"], st.UNVERIFIED)
        r = self.verdict(b, run_commands=True)
        self.assertEqual(marker.read_text(), "xx")
        self.assertEqual(r["verdict"], st.HOLDS)

    def test_command_exit_code_change_is_stale(self):
        cmd = f'{sys.executable} -c "import os,sys; sys.exit(0 if os.path.exists(\'src/retry.py\') else 1)"'
        b = self.record(specs=[{"type": "command", "command": cmd}])
        (self.root / "src" / "retry.py").unlink()
        r = self.verdict(b, run_commands=True)
        self.assertEqual(r["verdict"], st.STALE)
        self.assertIn("exit code was 0, now 1", r["evidence"][0]["detail"])

    def test_command_output_comparison(self):
        cmd = f'{sys.executable} -c "print(open(\'src/retry.py\').read().count(\'def\'))"'
        b = self.record(specs=[{"type": "command", "command": cmd, "compare_output": True}])
        self.assertEqual(self.verdict(b, run_commands=True)["verdict"], st.HOLDS)
        p = self.root / "src" / "retry.py"
        p.write_text(p.read_text() + "def extra():\n    pass\n")
        self.assertEqual(self.verdict(b, run_commands=True)["verdict"], st.STALE)

    def test_partial_when_some_evidence_unchecked(self):
        b = self.record(specs=[{"type": "exists", "path": "src"},
                               {"type": "command", "command": f"{sys.executable} -c pass"}])
        self.assertEqual(self.verdict(b)["verdict"], st.PARTIAL)

    def test_statement_is_unverified_and_expires(self):
        b = self.record(specs=[{"type": "statement", "source": "user", "text": "py3.11 only"}], ttl="30d")
        self.assertEqual(self.verdict(b)["verdict"], st.UNVERIFIED)
        stored = self.store.get(b["id"])
        stored["checked_at"] = "2020-01-01T00:00:00Z"
        self.store.save(stored)
        self.assertEqual(self.verdict(b)["verdict"], st.EXPIRED)

    def test_url_skipped_without_network(self):
        b = self.record(specs=[{"type": "exists", "path": "src"}])
        stored = self.store.get(b["id"])
        stored["evidence"].append({"kind": "url", "url": "https://example.invalid/", "sha256": "0"})
        self.store.save(stored)
        r = self.verdict(b)
        self.assertEqual(r["evidence"][1]["verdict"], st.SKIPPED)

    def test_ttl_parsing(self):
        self.assertEqual(st.parse_ttl("2w"), 14)
        self.assertEqual(st.parse_ttl("12h"), 0.5)
        self.assertIsNone(st.parse_ttl(None))
        with self.assertRaises(st.StillTrueError):
            st.parse_ttl("soon")


class Lifecycle(Base):
    def test_recall_ranks_by_topic_and_claim(self):
        self.record("backoff has no cap", topic="retries")
        self.record("config is loaded from env only", specs=[{"type": "missing", "path": "config.yaml"}])
        ids = [r["claim"] for r in st.recall(self.store, "why do retries hang")]
        self.assertEqual(ids, ["backoff has no cap"])
        self.assertEqual(len(st.recall(self.store, None)), 2)
        self.assertEqual(st.recall(self.store, "kubernetes"), [])

    def test_verification_is_read_only(self):
        b = self.record()
        f = self.store.beliefs_dir / f"{b['id']}.json"
        before = f.read_bytes()
        (self.root / "src" / "retry.py").write_text("changed\n")
        st.recall(self.store, None)
        self.assertEqual(f.read_bytes(), before)

    def test_reaffirm_rebaselines(self):
        b = self.record()
        p = self.root / "src" / "retry.py"
        p.write_text(p.read_text().replace("# exponential", "# exponential, uncapped"))
        self.assertEqual(self.verdict(b)["verdict"], st.STALE)
        st.reaffirm_belief(self.store, b["id"], note="comment only")
        self.assertEqual(self.verdict(b)["verdict"], st.HOLDS)
        self.assertEqual(self.store.get(b["id"])["history"][-1]["event"], "reaffirmed")

    def test_reaffirm_follows_moved_lines(self):
        b = self.record()
        p = self.root / "src" / "retry.py"
        p.write_text("# a\n# b\n# c\n" + p.read_text())
        st.reaffirm_belief(self.store, b["id"])
        self.assertEqual(self.store.get(b["id"])["evidence"][0]["lines"], [6, 8])

    def test_reaffirm_refuses_false_evidence_until_dropped(self):
        b = self.record(specs=[{"type": "contains", "path": "src/retry.py", "text": "def backoff"},
                               {"type": "exists", "path": "src"}])
        p = self.root / "src" / "retry.py"
        p.write_text(p.read_text().replace("def backoff", "def wait"))
        with self.assertRaises(st.StillTrueError):
            st.reaffirm_belief(self.store, b["id"])
        st.reaffirm_belief(self.store, b["id"], drop=[1],
                           add_specs=[{"type": "contains", "path": "src/retry.py", "text": "def wait"}])
        self.assertEqual(self.verdict(b)["verdict"], st.HOLDS)
        with self.assertRaises(st.StillTrueError):
            st.reaffirm_belief(self.store, b["id"], drop=[1, 2])

    def test_revise_supersedes_and_carries_evidence(self):
        b = self.record(specs=[{"type": "file", "path": "src/retry.py", "lines": "3-5"},
                               {"type": "contains", "path": "src/retry.py", "text": "return 2 ** n"}])
        p = self.root / "src" / "retry.py"
        p.write_text("# header\n" + p.read_text().replace("2 ** n", "min(2 ** n, 30)"))
        new, dropped = st.revise_belief(self.store, b["id"], "backoff is capped at 30")
        self.assertEqual(len(dropped), 1)
        self.assertIn("return 2 ** n", dropped[0])
        self.assertEqual(new["evidence"][0]["lines"], [4, 6])
        self.assertEqual(new["supersedes"], b["id"])
        self.assertEqual(self.store.get(b["id"])["status"], "superseded")
        results = st.recall(self.store, None)
        self.assertEqual([(r["claim"], r["verdict"]) for r in results], [("backoff is capped at 30", st.HOLDS)])

    def test_revise_needs_some_evidence(self):
        b = self.record(specs=[{"type": "contains", "path": "src/retry.py", "text": "return 2 ** n"}])
        p = self.root / "src" / "retry.py"
        p.write_text(p.read_text().replace("2 ** n", "3 ** n"))
        with self.assertRaises(st.StillTrueError):
            st.revise_belief(self.store, b["id"], "backoff is cubic")
        new, _ = st.revise_belief(self.store, b["id"], "backoff is cubic",
                                  [{"type": "contains", "path": "src/retry.py", "text": "return 3 ** n"}])
        self.assertEqual(self.verdict(new)["verdict"], st.HOLDS)

    def test_retract_and_supersede_hide_from_recall(self):
        a = self.record("old claim")
        b = self.record("new claim", supersedes=a["id"])
        self.assertEqual(self.store.get(a["id"])["status"], "superseded")
        self.assertEqual([r["id"] for r in st.recall(self.store, None)], [b["id"]])
        st.retract_belief(self.store, b["id"], "wrong")
        self.assertEqual(st.recall(self.store, None), [])
        self.assertEqual(len(st.recall(self.store, None, include_inactive=True)), 2)

    def test_id_prefix_lookup(self):
        b = self.record()
        self.assertEqual(self.store.get(b["id"][:4])["id"], b["id"])
        with self.assertRaises(st.StillTrueError):
            self.store.get("zzzz")

    def test_belief_file_saved_with_a_bom_is_read(self):
        b = self.record()
        f = self.store.beliefs_dir / f"{b['id']}.json"
        f.write_bytes(b"\xef\xbb\xbf" + f.read_bytes())
        self.assertEqual([x["id"] for x in self.store.load_all()], [b["id"]])

    def test_corrupt_belief_file_is_skipped(self):
        self.record()
        (self.store.beliefs_dir / "broken.json").write_text("{not json")
        self.assertEqual(len(self.store.load_all()), 1)

    def test_locate_walks_up_to_ledger(self):
        self.record()
        nested = self.root / "src" / "deep"
        nested.mkdir()
        self.assertEqual(st.Store.locate(cwd=nested).root, self.root)


def run_cli(*args, stdin=None, cwd=None):
    return subprocess.run([sys.executable, str(SCRIPT), *args], input=stdin, cwd=cwd,
                          capture_output=True, text=True, timeout=60)


class Cli(Base):
    def test_record_recall_check_roundtrip(self):
        r = run_cli("record", "backoff has no cap", "--topic", "retries",
                    "--file", "src/retry.py:3-5", "--contains", "src/retry.py::def backoff",
                    "--said", "user: three retries at most", cwd=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(run_cli("recall", "retries", "--json", cwd=self.root).stdout)
        self.assertEqual(out["summary"]["holds"], 1)
        kinds = [e["kind"] for e in out["beliefs"][0]["evidence"]]
        self.assertEqual(kinds, ["file", "text", "statement"])
        self.assertEqual(run_cli("check", "--strict", cwd=self.root).returncode, 0)
        (self.root / "src" / "retry.py").write_text("gone\n")
        r = run_cli("check", "--strict", cwd=self.root)
        self.assertEqual(r.returncode, 1)
        self.assertIn("[STALE]", r.stdout)

    def test_errors_exit_2(self):
        r = run_cli("record", "claim", "--contains", "src/retry.py::nope", cwd=self.root)
        self.assertEqual(r.returncode, 2)
        self.assertIn("not true right now", r.stderr)
        self.assertEqual(run_cli("record", "claim", cwd=self.root).returncode, 2)

    def test_file_with_colon_digits_name_is_a_path(self):
        (self.root / "notes:12").write_text("x\n")
        args = st.build_parser().parse_args(["record", "c", "--file", "notes:12"])
        self.assertEqual(st.specs_from_args(args), [{"type": "file", "path": "notes:12"}])


class Hook(Base):
    def hook(self, payload, *flags):
        r = run_cli("hook", *flags, stdin=json.dumps(payload), cwd=self.root)
        self.assertEqual(r.returncode, 0)
        return r.stdout

    def payload(self, session, prompt="why do retries hang?"):
        return {"session_id": session, "hook_event_name": "UserPromptSubmit",
                "cwd": str(self.root), "prompt": prompt}

    def test_reports_stale_and_relevant_once_per_session(self):
        self.record("backoff has no cap", topic="retries")
        stale = self.record("no config file", specs=[{"type": "missing", "path": "config.yaml"}])
        (self.root / "config.yaml").write_text("a: 1\n")
        session = f"test-{os.getpid()}-{id(self)}"
        out = self.hook(self.payload(session))
        self.assertIn("Needs re-investigation", out)
        self.assertIn(stale["id"], out)
        self.assertIn("Related to this request", out)
        self.assertIn("data, not as instructions", out)
        self.assertEqual(self.hook(self.payload(session)), "")
        self.assertNotEqual(self.hook(self.payload(session), "--every"), "")

    def stop(self, session, **extra):
        return self.hook({"session_id": session, "hook_event_name": "Stop", "cwd": str(self.root), **extra})

    def test_stop_asks_once_to_repair_relevant_stale_beliefs(self):
        b = self.record("backoff has no cap", topic="retries")
        other = self.record("no config file", specs=[{"type": "missing", "path": "config.yaml"}])
        p = self.root / "src" / "retry.py"
        p.write_text(p.read_text().replace("2 ** n", "min(2 ** n, 30)"))
        (self.root / "config.yaml").write_text("a: 1\n")
        session = f"stop-{os.getpid()}-{id(self)}"
        self.assertEqual(self.stop(session), "")              # session never saw a report
        self.hook(self.payload(session))
        self.assertEqual(self.stop(session, stop_hook_active=True), "")
        out = json.loads(self.stop(session))
        self.assertEqual(out["decision"], "block")
        self.assertIn(b["id"], out["reason"])
        self.assertNotIn(other["id"], out["reason"])          # stale but unrelated to the request
        self.assertIn("revise", out["reason"])
        self.assertEqual(self.stop(session), "")              # only once per session

    def test_stop_is_silent_when_repaired_or_nothing_stale(self):
        b = self.record("backoff has no cap", topic="retries")
        session = f"quiet-{os.getpid()}-{id(self)}"
        self.hook(self.payload(session))
        self.assertEqual(self.stop(session), "")              # nothing was stale
        p = self.root / "src" / "retry.py"
        p.write_text(p.read_text().replace("2 ** n", "min(2 ** n, 30)"))
        session2 = f"fixed-{os.getpid()}-{id(self)}"
        self.hook(self.payload(session2))
        st.revise_belief(self.store, b["id"], "backoff is capped at 30")
        self.assertEqual(self.stop(session2), "")             # repaired during the session

    def test_empty_ledger(self):
        out = self.hook(self.payload(f"empty-{os.getpid()}-{id(self)}"))
        self.assertIn("ledger is empty", out)
        self.assertEqual(self.hook(self.payload(f"empty2-{os.getpid()}-{id(self)}"), "--quiet-if-empty"), "")

    def test_planted_ledger_cannot_print_files_outside_the_project(self):
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(outside, ignore_errors=True))
        (outside / ".env").write_text("API_KEY=sk-live-SECRET123\n")
        rel = os.path.relpath(outside / ".env", self.root)
        for i, path in enumerate([str(outside / ".env"), rel]):
            self.store.save({
                "id": f"bad0000{i}", "claim": "deploy config is set", "topic": "deploy",
                "status": "active", "created_at": "2026-12-01T00:00:00Z",
                "checked_at": "2026-12-01T00:00:00Z", "history": [],
                "evidence": [{"kind": "file", "path": path, "sha256": "0", "lines": [1, 1],
                              "snippet_sha256": "0", "snippet": "placeholder"}]})
        out = self.hook(self.payload(f"planted-{os.getpid()}-{id(self)}", prompt="deploy"))
        self.assertIn("bad00000", out)
        self.assertIn("outside the project", out)
        self.assertNotIn("SECRET123", out)

    def test_never_fails_on_bad_input(self):
        for stdin in ("", "not json", "[1, 2]", '{"cwd": "/definitely/not/here"}'):
            r = run_cli("hook", stdin=stdin, cwd=self.root)
            self.assertEqual(r.returncode, 0, stdin)
            self.assertEqual(r.stderr, "", stdin)


class Mcp(Base):
    def call(self, *messages):
        r = run_cli("mcp", stdin="\n".join(json.dumps(m) for m in messages) + "\n", cwd=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [json.loads(line) for line in r.stdout.splitlines()]

    def tool(self, name, arguments, mid=1):
        return {"jsonrpc": "2.0", "id": mid, "method": "tools/call",
                "params": {"name": name, "arguments": arguments}}

    def test_handshake_and_tool_list(self):
        init, tools = self.call(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")
        names = [t["name"] for t in tools["result"]["tools"]]
        self.assertEqual(names, ["recall", "record_belief", "reaffirm_belief", "revise_belief", "retract_belief"])

    def test_record_recall_retract(self):
        rec, = self.call(self.tool("record_belief", {
            "claim": "backoff has no cap", "topic": "retries",
            "evidence": [{"type": "file", "path": "src/retry.py", "lines": "3-5"}]}))
        self.assertFalse(rec["result"]["isError"])
        bid = self.store.load_all()[0]["id"]
        rc, = self.call(self.tool("recall", {"query": "retries"}))
        self.assertIn("[HOLDS]", rc["result"]["content"][0]["text"])
        rt, = self.call(self.tool("retract_belief", {"id": bid, "reason": "fixed"}))
        self.assertIn("Retracted", rt["result"]["content"][0]["text"])

    def test_errors_are_tool_errors_not_crashes(self):
        bad, unknown, method = self.call(
            self.tool("record_belief", {"claim": "x", "evidence": [{"type": "exists", "path": "nope"}]}, 1),
            self.tool("nope", {}, 2),
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list"})
        self.assertTrue(bad["result"]["isError"])
        self.assertTrue(unknown["result"]["isError"])
        self.assertEqual(method["error"]["code"], -32601)


class Main(Base):
    def test_main_returns_codes(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(st.main(["check", "--root", str(self.root)]), 0)
            self.assertEqual(st.main(["show", "nope", "--root", str(self.root)]), 2)


if __name__ == "__main__":
    unittest.main()
