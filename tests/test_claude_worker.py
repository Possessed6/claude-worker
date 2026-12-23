#!/usr/bin/env python3
"""Offline test suite for claude-worker (stdlib unittest, no real model calls)."""

import contextlib
import fcntl
import importlib.machinery
import importlib.util
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
WRAPPER = REPO / "claude-worker"
FAKE = REPO / "tests" / "fake_claude.py"
REAL_SKILL = REPO / "SKILL.md"
REAL_OPENAI = REPO / "agents" / "openai.yaml"

_MOD_COUNTER = [0]


def load_module(home, state=None, cfg=None):
    _MOD_COUNTER[0] += 1
    env = {
        "HOME": str(home),
        "CLAUDE_WORKER_STATE_DIR": str(state or (Path(home) / ".local/state/claude-worker")),
        "CLAUDE_WORKER_CONFIG": str(cfg or (Path(home) / "config.toml")),
    }
    with mock.patch.dict(os.environ, env):
        name = f"cw_test_{_MOD_COUNTER[0]}"
        loader = importlib.machinery.SourceFileLoader(name, str(WRAPPER))
        spec = importlib.util.spec_from_loader(name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.root = self.home / "root"
        self.root.mkdir()
        self.dirA = self.root / "a"
        self.dirA.mkdir()
        self.dirB = self.root / "b"
        self.dirB.mkdir()
        self.outside = Path(self.tmp.name) / "outside"
        self.outside.mkdir()
        self.state = self.home / ".local" / "state" / "claude-worker"
        self.cfg_path = self.home / "config.toml"
        self.fake_log = self.home / "fake.log"
        self.env = dict(os.environ)
        self.env.update({
            "HOME": str(self.home),
            "CLAUDE_WORKER_CONFIG": str(self.cfg_path),
            "CLAUDE_WORKER_STATE_DIR": str(self.state),
            "FAKE_CLAUDE_LOG": str(self.fake_log),
            # simulated auth env so offline tests do not depend on host env
            "ANTHROPIC_AUTH_TOKEN": "simulated-auth-token",
        })
        self.write_config()

    def write_config(self, text=None, **over):
        if text is None:
            vals = {
                "allowed_roots": f'["{self.root}"]',
                "binary": f'"{FAKE}"',
                "max_concurrent": "4",
                "queue_timeout_s": "5",
                "total_timeout_s": "10",
                "stall_timeout_s": "5",
            }
            vals.update({k: str(v) for k, v in over.items()})
            text = "\n".join(f"{k} = {v}" for k, v in vals.items()) + "\n"
        self.cfg_path.write_text(text, encoding="utf-8")

    def run_cw(self, args, cwd=None, env_extra=None, timeout=30):
        env = dict(self.env)
        if env_extra:
            env.update(env_extra)
        return subprocess.run([sys.executable, str(WRAPPER)] + list(args),
                              cwd=str(cwd or self.home), env=env,
                              capture_output=True, text=True, timeout=timeout)

    def popen_cw(self, args, cwd=None, env_extra=None):
        env = dict(self.env)
        if env_extra:
            env.update(env_extra)
        return subprocess.Popen([sys.executable, str(WRAPPER)] + list(args),
                                cwd=str(cwd or self.home), env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def parse(self, res):
        self.assertTrue(res.stdout.strip(), f"empty stdout; stderr={res.stderr!r}")
        try:
            d = json.loads(res.stdout)
        except Exception as e:
            self.fail(f"stdout not single JSON: {e}: {res.stdout[:500]!r}")
        self.assertIsInstance(d, dict)
        return d

    def fake_entries(self):
        if not self.fake_log.is_file():
            return []
        return [json.loads(x) for x in self.fake_log.read_text().splitlines() if x.strip()]

    def make_skills(self, content=None):
        txt = content if content is not None else REAL_SKILL.read_text(encoding="utf-8")
        for p in (self.home / ".agents/skills/claude-worker/SKILL.md",
                  self.home / ".claude/skills/claude-worker/SKILL.md"):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(txt, encoding="utf-8")
        oy = self.home / ".agents/skills/claude-worker/agents/openai.yaml"
        oy.parent.mkdir(parents=True, exist_ok=True)
        oy.write_text(REAL_OPENAI.read_text(encoding="utf-8"), encoding="utf-8")


class TestConfigUnit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.mod = load_module(self.home)

    def test_defaults(self):
        cfg = self.mod.load_config(self.home / "nonexistent.toml")
        self.assertEqual(cfg["max_concurrent"], 4)
        self.assertEqual(cfg["queue_timeout_s"], 300)
        self.assertEqual(cfg["total_timeout_s"], 900)
        self.assertEqual(cfg["stall_timeout_s"], 180)
        self.assertIs(cfg["allow_write"], False)
        self.assertIs(cfg["log_thinking"], False)
        self.assertEqual(cfg["allowed_roots"], ["~"])
        self.assertEqual(cfg["extra_deny_paths"], [])

    def test_parse_comments_and_types(self):
        vals, lines = self.mod.parse_config_text(
            'a = 1  # inline comment\nb = "x # not comment" # tail\nc = true\nd = ["~/x", "/y"] # arr\n')
        self.assertEqual(vals["a"], 1)
        self.assertEqual(vals["b"], "x # not comment")
        self.assertIs(vals["c"], True)
        self.assertEqual(vals["d"], ["~/x", "/y"])
        self.assertEqual(lines["a"], 1)

    def test_strict_errors(self):
        m = self.mod
        cases = {
            'allow_write = "false"': "expected boolean",
            'allow_write = true # ok\nallow_write = false': "duplicate key",
            'max_concurent = 1': "unknown key",
            'max_concurrent = "two"': "expected integer",
            'max_concurrent = -1': "must be >= 0",
            'total_timeout_s = 0': "must be > 0",
            'stall_timeout_s = "5"': "expected number",
            'allowed_roots = "~"': "expected array",
            'allowed_roots = []': "must not be empty",
            'allowed_roots = ["relative/path"]': "not absolute",
            'binary = true': "expected string",
            'default_effort = "turbo"': "invalid effort",
            'deny_name_globs = 5': "expected array",
            'foo =': "empty value",
            '[section]': "tables are not supported",
            'flag = maybe': "unrecognized value",
        }
        for text, needle in cases.items():
            with self.subTest(text=text):
                path = self.home / "c.toml"
                path.write_text(text + "\n")
                with self.assertRaises(m.WorkerError) as cm:
                    m.load_config(path)
                self.assertEqual(cm.exception.code, "INVALID_CONFIG")
                self.assertIn(needle, cm.exception.message.lower())

    def test_extra_deny_paths_empty_allowed(self):
        p = self.home / "c.toml"
        p.write_text('allowed_roots = ["~"]\nextra_deny_paths = []\n')
        cfg = self.mod.load_config(p)
        self.assertEqual(cfg["extra_deny_paths"], [])


class TestUnitFunctions(Base):
    def test_env_strip_and_depth(self):
        m = load_module(self.home)
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "x",
                                          "ANTHROPIC_AUTH_TOKEN": "keepme"}):
            env = m.build_env(m.DEFAULT_CONFIG)
            self.assertNotIn("CLAUDECODE", env)
            self.assertNotIn("CLAUDE_CODE_ENTRYPOINT", env)
            self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "keepme")
            env["CLAUDE_WORKER_DEPTH"] = "3"
            with mock.patch.dict(os.environ, env, clear=True):
                with self.assertRaises(m.WorkerError) as cm:
                    m.build_env(m.DEFAULT_CONFIG)
                self.assertEqual(cm.exception.code, "INVALID_CONFIG")

    def test_validate_cwd_and_symlink_escape(self):
        m = load_module(self.home)
        cfg = {"allowed_roots": [str(self.root)]}
        self.assertEqual(m.validate_cwd(str(self.dirA), cfg), str(self.dirA))
        with self.assertRaises(m.WorkerError) as cm:
            m.validate_cwd(str(self.outside), cfg)
        self.assertEqual(cm.exception.code, "CWD_NOT_ALLOWED")
        link = self.dirA / "escape"
        os.symlink(str(self.outside), str(link))
        with self.assertRaises(m.WorkerError) as cm:
            m.validate_cwd(str(link), cfg)
        self.assertEqual(cm.exception.code, "CWD_NOT_ALLOWED")
        with self.assertRaises(m.WorkerError) as cm:
            m.validate_cwd(str(self.dirA / "nope"), cfg)
        self.assertEqual(cm.exception.code, "INVALID_CWD")

    def test_path_denied_and_guard_cli(self):
        cfg = json.loads(json.dumps(self.mod_defaults()))
        # Build a real config file in temp home for the guard subprocess.
        cfg_text = (f'allowed_roots = ["{self.root}"]\n'
                    f'extra_deny_paths = ["{self.dirA}/secretdir"]\n')
        self.cfg_path.write_text(cfg_text)
        normal = self.dirA / "normal.c"
        normal.write_text("int main(){}")
        env_file = self.dirA / ".env"
        env_file.write_text("X=1")
        (self.home / ".ssh").mkdir()
        (self.home / ".ssh" / "id_rsa").write_text("dummy")
        link = self.dirA / "link"
        os.symlink(str(self.home / ".ssh"), str(link))

        def guard(payload):
            return subprocess.run([sys.executable, str(WRAPPER), "__guard"],
                                  input=json.dumps(payload), capture_output=True, text=True,
                                  env=self.env, cwd=str(self.dirA))

        # allowed
        r = guard({"tool_name": "Read", "tool_input": {"file_path": str(normal)}, "cwd": str(self.dirA)})
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")
        # denied by default path (~/.ssh)
        r = guard({"tool_name": "Read", "tool_input": {"file_path": str(self.home / ".ssh/id_rsa")},
                   "cwd": str(self.dirA)})
        self.assertEqual(r.returncode, 0)
        out = json.loads(r.stdout)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        # symlink resolves into denied location
        r = guard({"tool_name": "Read", "tool_input": {"file_path": str(link / "id_rsa")},
                   "cwd": str(self.dirA)})
        self.assertIn("deny", r.stdout)
        # name glob (.env) relative path
        r = guard({"tool_name": "Read", "tool_input": {"file_path": ".env"}, "cwd": str(self.dirA)})
        self.assertIn("deny", r.stdout)
        # extra deny path
        (self.dirA / "secretdir").mkdir()
        r = guard({"tool_name": "Read", "tool_input": {"file_path": str(self.dirA / "secretdir/x")},
                   "cwd": str(self.dirA)})
        self.assertIn("deny", r.stdout)
        # state dir denied
        r = guard({"tool_name": "Read", "tool_input": {"file_path": str(self.state / "calls.jsonl")},
                   "cwd": str(self.dirA)})
        self.assertIn("deny", r.stdout)
        # Glob traversal pattern denied
        r = guard({"tool_name": "Glob", "tool_input": {"pattern": "../*", "path": str(self.dirA)},
                   "cwd": str(self.dirA)})
        self.assertIn("deny", r.stdout)
        # Grep denied path
        r = guard({"tool_name": "Grep", "tool_input": {"pattern": "x", "path": str(self.home / ".ssh")},
                   "cwd": str(self.dirA)})
        self.assertIn("deny", r.stdout)
        # missing file_path fail-closed
        r = guard({"tool_name": "Read", "tool_input": {}, "cwd": str(self.dirA)})
        self.assertIn("deny", r.stdout)

    def mod_defaults(self):
        return dict(load_module(self.home).DEFAULT_CONFIG)

    def test_guard_add_dir_normal_allowed_sensitive_denied(self):
        dl = self.dirB / "normal.txt"
        dl.write_text("ok")
        deny = self.dirB / ".env"
        deny.write_text("X=1")
        secretdir = self.dirB / "secretdir"
        secretdir.mkdir()
        secret = secretdir / "dummy.txt"
        secret.write_text("dummy")
        self.cfg_path.write_text(
            f'allowed_roots = ["{self.root}"]\nextra_deny_paths = ["{secretdir}"]\n')

        def guard(payload):
            return subprocess.run([sys.executable, str(WRAPPER), "__guard"],
                                  input=json.dumps(payload), capture_output=True, text=True,
                                  env=self.env, cwd=str(self.dirA))
        # a normal file inside an add-dir directory is allowed
        r = guard({"tool_name": "Read", "tool_input": {"file_path": str(dl)}, "cwd": str(self.dirA)})
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")
        # deny_name_globs still applies inside add-dir
        r = guard({"tool_name": "Read", "tool_input": {"file_path": str(deny)}, "cwd": str(self.dirA)})
        self.assertEqual(r.returncode, 0)
        self.assertIn("deny", r.stdout)
        # deny_paths / extra_deny_paths still apply inside add-dir
        r = guard({"tool_name": "Read", "tool_input": {"file_path": str(secret)}, "cwd": str(self.dirA)})
        self.assertEqual(r.returncode, 0)
        self.assertIn("deny", r.stdout)

    def test_guard_missing_path_and_cwd_denies(self):
        self.cfg_path.write_text(f'allowed_roots = ["{self.root}"]\n')
        def guard(payload):
            return subprocess.run([sys.executable, str(WRAPPER), "__guard"],
                                  input=json.dumps(payload), capture_output=True, text=True,
                                  env=self.env, cwd=str(self.dirA))
        for tool in ("Glob", "Grep"):
            r = guard({"tool_name": tool, "tool_input": {"pattern": "*.txt"}})
            self.assertEqual(r.returncode, 0)
            self.assertIn("deny", r.stdout, f"{tool} without path/cwd must be denied")
        # with cwd present an allowed path is still fine
        r = guard({"tool_name": "Grep", "tool_input": {"pattern": "x"}, "cwd": str(self.dirA)})
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")

    def test_harden_rejects_symlinked_state_root(self):
        m = load_module(self.home)
        real = self.home / "real_state"
        real.mkdir()
        f = real / "calls.jsonl"
        f.write_text("x")
        os.chmod(real, 0o755)
        os.chmod(f, 0o644)
        link = self.home / "state_link"
        os.symlink(str(real), str(link))
        m.STATE_DIR = link
        with self.assertRaises(m.WorkerError) as cm:
            m.harden_state_tree()
        self.assertEqual(cm.exception.code, "AUDIT_ERROR")
        with self.assertRaises(m.WorkerError) as cm:
            m.ensure_dirs()
        self.assertEqual(cm.exception.code, "AUDIT_ERROR")
        # external target untouched
        self.assertEqual(stat.S_IMODE(real.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o644)

    def test_guard_settings_content(self):
        m = load_module(self.home)
        s = json.loads(m.build_guard_settings(m.DEFAULT_CONFIG))
        rules = s["permissions"]["deny"]
        self.assertTrue(any(r.startswith("Read(//") and ".ssh" in r for r in rules))
        self.assertTrue(any(".env" in r for r in rules))
        hook = s["hooks"]["PreToolUse"][0]
        self.assertIn("__guard", hook["hooks"][0]["command"])
        self.assertEqual(hook["hooks"][0]["onFailure"], "block")

    def test_html_render_escape_thinking_and_redaction(self):
        m = load_module(self.home)
        cfg = dict(m.DEFAULT_CONFIG)
        items = [
            {"kind": "text", "role": "assistant", "text": "<script>alert(1)</script> & <b>x</b>"},
            {"kind": "thinking", "text": "SECRET_THINKING"},
            {"kind": "tool_use", "title": "Read", "text": '{"file_path": "/x"}'},
            {"kind": "tool_result", "text": "github_pat_ABCDEFGHIJKLMNOPQRSTUV123456"},
            {"kind": "result", "is_error": False, "text": "done", "meta": "m"},
        ]
        h = m.render_html([("k", "v")], items, cfg)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", h)
        self.assertNotIn("<script>alert(1)</script>", h)
        self.assertNotIn("SECRET_THINKING", h)
        self.assertIn("最终汇报", h)
        self.assertIn("claude-worker 调用记录", h)
        self.assertIn("[REDACTED]", h)
        self.assertIn("Content-Security-Policy", h)
        cfg2 = dict(cfg, log_thinking=True)
        h2 = m.render_html([("k", "v")], items, cfg2)
        self.assertIn("SECRET_THINKING", h2)
        self.assertIn("思考过程", h2)

    def test_event_line_thinking_and_truncation(self):
        m = load_module(self.home)
        cfg = dict(m.DEFAULT_CONFIG)
        msg = {"type": "assistant", "message": {"content": [
            {"type": "thinking", "thinking": "SECRET_THINKING"},
            {"type": "text", "text": "A" * 500000}]}}
        line = m.prepare_event_line(msg, cfg)
        self.assertNotIn("SECRET_THINKING", line)
        obj = json.loads(line)
        self.assertEqual(obj["message"]["content"][0], {"type": "thinking", "omitted": True})
        self.assertLessEqual(len(line.encode()), cfg["event_line_max_kb"] * 1024)
        t = m.truncate_text("x" * 1000, 100)
        self.assertIn("truncated", t)
        self.assertLess(len(t), 200)

    def test_event_writer_cap_and_perms(self):
        m = load_module(self.home)
        m.STATE_DIR = self.home / "st"
        m.ensure_dirs()
        m.harden_state_tree()
        cfg = dict(m.DEFAULT_CONFIG, session_events_cap_mb=0.02)  # ~20 KiB
        sid = "11111111-1111-1111-1111-111111111111"
        w = m.EventWriter(cfg, sid=sid, call_id="cid")
        big = json.dumps({"type": "assistant", "text": "B" * 1000})
        for _ in range(100):
            w.write(big)
        w.close()
        self.assertTrue(w.truncated)
        data = w.path.read_text(encoding="utf-8")
        self.assertIn("event_log_truncated", data)
        self.assertEqual(stat.S_IMODE(w.path.stat().st_mode), 0o600)

    def test_harden_state_tree_refuses_symlink_and_fixes_perms(self):
        m = load_module(self.home)
        m.STATE_DIR = self.home / "st"
        m.STATE_DIR.mkdir()
        f = m.STATE_DIR / "calls.jsonl"
        f.write_text("x")
        os.chmod(m.STATE_DIR, 0o755)
        os.chmod(f, 0o644)
        m.harden_state_tree()
        self.assertEqual(stat.S_IMODE(m.STATE_DIR.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        outside = self.outside / "ext"
        outside.write_text("keep")
        os.chmod(outside, 0o644)
        os.symlink(str(outside), str(m.STATE_DIR / "evil"))
        with self.assertRaises(m.WorkerError) as cm:
            m.harden_state_tree()
        self.assertEqual(cm.exception.code, "AUDIT_ERROR")
        self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o644)

    def test_prune_skips_active_and_current(self):
        m = load_module(self.home)
        m.STATE_DIR = self.home / "st"
        (m.STATE_DIR / "events").mkdir(parents=True)
        (m.STATE_DIR / "transcripts").mkdir(parents=True)
        (m.STATE_DIR / "locks").mkdir(parents=True)
        sids = [f"00000000-0000-0000-0000-00000000000{i}" for i in range(4)]
        now = time.time()
        for i, sid in enumerate(sids):
            e = m.STATE_DIR / "events" / f"{sid}.jsonl"
            t = m.STATE_DIR / "transcripts" / f"20260101-000000-{sid}.html"
            e.write_bytes(b"e" * (60 * 1024))
            t.write_bytes(b"h" * 1024)
            os.utime(e, (now - 1000 + i, now - 1000 + i))
            os.utime(t, (now - 1000 + i, now - 1000 + i))
        # hold lock on sids[0] (oldest, active)
        lf = open(m.STATE_DIR / "locks" / f"session-{sids[0]}.lock", "a+")
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        self.addCleanup(lf.close)
        cfg = dict(m.DEFAULT_CONFIG, events_total_cap_mb=0.12, transcripts_total_cap_mb=0.01)
        m.prune_storage(cfg, current_sid=sids[3])
        self.assertTrue((m.STATE_DIR / "events" / f"{sids[0]}.jsonl").exists(),
                        "active session must not be pruned")
        self.assertTrue((m.STATE_DIR / "events" / f"{sids[3]}.jsonl").exists(),
                        "current session must not be pruned")
        # oldest inactive (sids[1]) should be gone
        self.assertFalse((m.STATE_DIR / "events" / f"{sids[1]}.jsonl").exists())
        self.assertFalse((m.STATE_DIR / "transcripts" / f"20260101-000000-{sids[1]}.html").exists())

    def test_calls_rotate(self):
        m = load_module(self.home)
        m.STATE_DIR = self.home / "st"
        m.ensure_dirs()
        idx = m.STATE_DIR / "calls.jsonl"
        idx.write_text("x" * 200)
        cfg = dict(m.DEFAULT_CONFIG, calls_index_cap_mb=0.0001)
        m._rotate_calls_index_unlocked(cfg)
        self.assertTrue((m.STATE_DIR / "calls.jsonl.1").exists())
        self.assertFalse(idx.exists())


class TestCallIntegration(Base):
    REQUIRED_KEYS = [
        "ok", "is_error", "result", "error", "error_code", "session_id", "call_id",
        "cwd", "original_cwd", "resumed", "resume_of", "model", "duration_s",
        "queue_duration_s", "usage", "total_cost_usd", "num_turns", "transcript",
        "events", "timeout", "exit_code",
    ]

    def test_happy_path_fields_perms_and_settings(self):
        r = self.run_cw(["run", "--cwd", str(self.dirA), "--caller", "t", "ECHO:hello"])
        self.assertEqual(r.returncode, 0, r.stderr)
        d = self.parse(r)
        for k in self.REQUIRED_KEYS:
            self.assertIn(k, d)
        self.assertTrue(d["ok"])
        self.assertFalse(d["is_error"])
        self.assertEqual(d["result"], "hello")
        self.assertIsNone(d["error"])
        self.assertIsNone(d["error_code"])
        self.assertFalse(d["resumed"])
        self.assertIsNone(d["resume_of"])
        self.assertEqual(d["cwd"], str(self.dirA))
        self.assertEqual(d["original_cwd"], str(self.dirA))
        self.assertEqual(d["add_dirs"], [])
        self.assertEqual(d["model"], "fake-model")
        self.assertRegex(d["session_id"], r"^[0-9a-f-]{36}$")
        self.assertRegex(d["call_id"], r"^[0-9a-f]{16}$")
        self.assertIsInstance(d["duration_s"], (int, float))
        self.assertIsInstance(d["queue_duration_s"], (int, float))
        self.assertIsInstance(d["usage"], dict)
        self.assertEqual(d["exit_code"], 0)
        # artifacts and permissions
        html = Path(d["transcript"])
        ev = Path(d["events"])
        self.assertTrue(html.is_file() and ev.is_file())
        for p in (html, ev, self.state / "calls.jsonl"):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        for p in (self.state, self.state / "events", self.state / "transcripts",
                  self.state / "locks", self.state / "sessions"):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o700)
        htxt = html.read_text(encoding="utf-8")
        self.assertIn("调用记录", htxt)
        self.assertIn("最终汇报", htxt)
        self.assertIn("只读", htxt)
        self.assertIn("估算费用", htxt)
        # session meta
        meta = json.loads((self.state / "sessions" / f"{d['session_id']}.json").read_text())
        self.assertEqual(meta["original_cwd"], str(self.dirA))
        self.assertIn(d["call_id"], meta["call_ids"])
        # fake CLI got expected flags/settings/env
        fe = self.fake_entries()[-1]
        self.assertEqual(fe["cwd"], str(self.dirA))
        self.assertEqual(fe["tools"], ["Read", "Grep", "Glob"])
        self.assertEqual(fe["add_dirs"], [])
        self.assertIn("--settings", fe["argv"])
        st = json.loads(fe["settings"])
        self.assertTrue(st["permissions"]["deny"])
        self.assertIn("__guard", st["hooks"]["PreToolUse"][0]["hooks"][0]["command"])
        self.assertFalse(fe["has_claudecode_env"])
        self.assertTrue(fe["has_auth_env"])
        self.assertEqual(fe["depth"], "1")
        # events init cwd
        first = json.loads(ev.read_text().splitlines()[0])
        self.assertEqual(first["cwd"], str(self.dirA))
        self.assertEqual(first["tools"], ["Read", "Grep", "Glob"])

    def test_write_refused_and_cwd_guard(self):
        r = self.run_cw(["run", "--write", "--cwd", str(self.dirA), "hi"])
        self.assertEqual(r.returncode, 2)
        d = self.parse(r)
        self.assertFalse(d["ok"])
        self.assertEqual(d["error_code"], "WRITE_DISABLED")
        self.assertEqual(self.fake_entries(), [])
        r = self.run_cw(["run", "--cwd", str(self.outside), "hi"])
        self.assertEqual(r.returncode, 2)
        d = self.parse(r)
        self.assertEqual(d["error_code"], "CWD_NOT_ALLOWED")
        self.assertFalse(d["ok"])
        self.assertEqual(self.fake_entries(), [])
        # symlink escape
        link = self.dirA / "esc"
        os.symlink(str(self.outside), str(link))
        r = self.run_cw(["run", "--cwd", str(link), "hi"])
        self.assertEqual(self.parse(r)["error_code"], "CWD_NOT_ALLOWED")

    def test_resume_restores_original_cwd(self):
        r1 = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:first"], cwd=self.dirB)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        d1 = self.parse(r1)
        sid = d1["session_id"]
        # resume invoked from dirB without --cwd
        r2 = self.run_cw(["resume", sid, "ECHO:second"], cwd=self.dirB)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        d2 = self.parse(r2)
        self.assertTrue(d2["ok"])
        self.assertEqual(d2["result"], "second")
        self.assertEqual(d2["session_id"], sid)
        self.assertEqual(d2["cwd"], str(self.dirA))
        self.assertEqual(d2["original_cwd"], str(self.dirA))
        self.assertTrue(d2["resumed"])
        self.assertEqual(d2["resume_of"], sid)
        fe = self.fake_entries()[-1]
        self.assertEqual(fe["cwd"], str(self.dirA))
        self.assertEqual(fe["resume"], sid)
        # init event of the second run recorded original cwd
        inits = []
        for line in Path(d2["events"]).read_text().splitlines():
            m = json.loads(line)
            if m.get("type") == "system" and m.get("subtype") == "init":
                inits.append(m)
        self.assertEqual(len(inits), 2)
        self.assertEqual(inits[-1]["cwd"], str(self.dirA))
        # calls index records correct cwd
        recs = [json.loads(x) for x in (self.state / "calls.jsonl").read_text().splitlines()]
        self.assertEqual(recs[-1]["cwd"], str(self.dirA))
        self.assertEqual(recs[-1]["original_cwd"], str(self.dirA))

    def test_run_resume_equivalence_and_explicit_cwd_switch(self):
        d1 = self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:one"]))
        sid = d1["session_id"]
        # run --resume behaves like resume
        r = self.run_cw(["run", "--resume", sid, "ECHO:two"], cwd=self.dirB)
        d2 = self.parse(r)
        self.assertEqual(d2["session_id"], sid)
        self.assertEqual(d2["cwd"], str(self.dirA))
        # explicit switch to dirB (allowed): child cwd changes, original stays dirA
        r = self.run_cw(["resume", sid, "--cwd", str(self.dirB), "ECHO:three"], cwd=self.dirA)
        d3 = self.parse(r)
        self.assertTrue(d3["ok"])
        self.assertEqual(d3["cwd"], str(self.dirB))
        self.assertEqual(d3["original_cwd"], str(self.dirA))
        self.assertEqual(self.fake_entries()[-1]["cwd"], str(self.dirB))
        # explicit cwd outside allowed rejected
        r = self.run_cw(["resume", sid, "--cwd", str(self.outside), "x"])
        self.assertEqual(self.parse(r)["error_code"], "CWD_NOT_ALLOWED")

    def test_historical_session_cwd_recovery_and_unknown(self):
        # historical session: only events init + calls record (no session meta)
        sid = "1922022e-5cac-44fb-bd0c-c14a167c2e09"
        (self.state / "events").mkdir(parents=True, exist_ok=True)
        (self.state / "events" / f"{sid}.jsonl").write_text(
            json.dumps({"type": "system", "subtype": "init", "cwd": str(self.dirA),
                        "session_id": sid, "tools": ["Glob", "Grep", "Read"]}) + "\n")
        with open(self.state / "calls.jsonl", "a") as f:
            f.write(json.dumps({"session_id": sid, "cwd": str(self.dirB), "resume_of": sid,
                                "ok": True}) + "\n")
        r = self.run_cw(["resume", sid, "ECHO:hist"], cwd=self.dirB)
        d = self.parse(r)
        self.assertTrue(d["ok"], d)
        self.assertEqual(d["cwd"], str(self.dirA))
        self.assertEqual(d["original_cwd"], str(self.dirA))
        # unknown session, no --cwd -> explicit error, not silent current dir
        unknown = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        r = self.run_cw(["resume", unknown, "hi"], cwd=self.dirB)
        d = self.parse(r)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(d["error_code"], "INVALID_CWD")
        self.assertIn("pass --cwd", d["error"])
        self.assertEqual(len(self.fake_entries()), 1)  # only the historical call ran
        # explicit --cwd allowed lets it proceed
        r = self.run_cw(["resume", unknown, "--cwd", str(self.dirB), "ECHO:new"], cwd=self.dirA)
        d = self.parse(r)
        self.assertTrue(d["ok"], d)
        self.assertEqual(d["cwd"], str(self.dirB))
        self.assertEqual(d["original_cwd"], str(self.dirB))

    def test_add_dir_validation_forwarding_and_records(self):
        dirc = self.root / "c"
        dirc.mkdir()
        fpath = self.dirA / "afile"
        fpath.write_text("x")
        for args, code in (
            (["run", "--cwd", str(self.dirA), "--add-dir", str(self.root / "missing"), "ECHO:x"], "INVALID_CWD"),
            (["run", "--cwd", str(self.dirA), "--add-dir", str(fpath), "ECHO:x"], "INVALID_CWD"),
            (["run", "--cwd", str(self.dirA), "--add-dir", str(self.outside), "ECHO:x"], "CWD_NOT_ALLOWED"),
        ):
            r = self.run_cw(args)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            d = self.parse(r)
            self.assertEqual(d["error_code"], code)
            self.assertEqual(self.fake_entries(), [])
        real_b = os.path.realpath(str(self.dirB))
        r = self.run_cw(["run", "--cwd", str(self.dirA), "--add-dir", str(self.dirB),
                         "--add-dir", str(self.dirB), "--add-dir", str(self.dirA), "ECHO:add"])
        self.assertEqual(r.returncode, 0, r.stderr)
        d = self.parse(r)
        self.assertTrue(d["ok"])
        self.assertEqual(d["add_dirs"], [real_b])
        fe = self.fake_entries()[-1]
        self.assertEqual(fe["add_dirs"], [real_b])
        idx = fe["argv"].index("--add-dir")
        self.assertEqual(fe["argv"][idx + 1:], [real_b])
        recs = [json.loads(x) for x in (self.state / "calls.jsonl").read_text().splitlines()]
        self.assertEqual(recs[-1]["add_dirs"], [real_b])
        meta = json.loads((self.state / "sessions" / f"{d['session_id']}.json").read_text())
        self.assertEqual(meta["add_dirs"], [real_b])

    def test_add_dir_resume_restore_override_and_reject(self):
        dirc = self.root / "c"
        dirc.mkdir()
        real_b = os.path.realpath(str(self.dirB))
        real_c = os.path.realpath(str(dirc))
        d1 = self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "--add-dir", str(self.dirB), "ECHO:one"]))
        sid = d1["session_id"]
        self.assertEqual(d1["add_dirs"], [real_b])
        # resume without --add-dir restores from session metadata
        d2 = self.parse(self.run_cw(["resume", sid, "ECHO:two"]))
        self.assertTrue(d2["ok"], d2)
        self.assertEqual(d2["add_dirs"], [real_b])
        self.assertEqual(self.fake_entries()[-1]["add_dirs"], [real_b])
        meta_path = self.state / "sessions" / f"{sid}.json"
        self.assertEqual(json.loads(meta_path.read_text())["add_dirs"], [real_b])
        # explicit --add-dir overrides and updates metadata
        d3 = self.parse(self.run_cw(["resume", sid, "--add-dir", str(dirc), "ECHO:three"]))
        self.assertTrue(d3["ok"], d3)
        self.assertEqual(d3["add_dirs"], [real_c])
        self.assertEqual(self.fake_entries()[-1]["add_dirs"], [real_c])
        self.assertEqual(json.loads(meta_path.read_text())["add_dirs"], [real_c])
        # restored out-of-roots directory is rejected without launching CLI
        meta = json.loads(meta_path.read_text())
        meta["add_dirs"] = [str(self.outside)]
        meta_path.write_text(json.dumps(meta))
        before = len(self.fake_entries())
        r = self.run_cw(["resume", sid, "ECHO:four"])
        self.assertEqual(r.returncode, 2)
        d = self.parse(r)
        self.assertEqual(d["error_code"], "CWD_NOT_ALLOWED")
        self.assertEqual(len(self.fake_entries()), before)
        # restored missing directory is rejected
        meta["add_dirs"] = [str(self.root / "gone")]
        meta_path.write_text(json.dumps(meta))
        r = self.run_cw(["resume", sid, "ECHO:five"])
        self.assertEqual(self.parse(r)["error_code"], "INVALID_CWD")
        self.assertEqual(len(self.fake_entries()), before)
        # corrupted add_dirs type in session metadata fails closed
        meta["add_dirs"] = "not-a-list"
        meta_path.write_text(json.dumps(meta))
        r = self.run_cw(["resume", sid, "ECHO:six"])
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.parse(r)["error_code"], "AUDIT_ERROR")
        self.assertEqual(len(self.fake_entries()), before)

    def test_dry_run_no_side_effects(self):
        real_b = os.path.realpath(str(self.dirB))
        r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA),
                         "--add-dir", str(self.dirB), "ECHO:x"])
        self.assertEqual(r.returncode, 0, r.stderr)
        d = self.parse(r)
        self.assertTrue(d["ok"])
        self.assertTrue(d["dry_run"])
        self.assertFalse(d["is_error"])
        self.assertEqual(d["cwd"], str(self.dirA))
        self.assertEqual(d["add_dirs"], [real_b])
        self.assertIsNone(d["session_id"])
        self.assertIsNone(d["call_id"])
        self.assertTrue(d["would_run"]["readonly"])
        self.assertEqual(d["would_run"]["add_dirs"], [real_b])
        self.assertEqual(self.fake_entries(), [])
        self.assertFalse(self.state.exists())
        for args, code in (
            (["run", "--dry-run", "--cwd", str(self.outside), "x"], "CWD_NOT_ALLOWED"),
            (["run", "--dry-run", "--cwd", str(self.dirA), "--add-dir", str(self.outside), "x"], "CWD_NOT_ALLOWED"),
            (["run", "--dry-run", "--write", "--cwd", str(self.dirA), "x"], "WRITE_DISABLED"),
        ):
            r = self.run_cw(args)
            self.assertEqual(r.returncode, 2, args)
            ed = self.parse(r)
            self.assertEqual(ed["error_code"], code)
            self.assertTrue(ed.get("dry_run"))
        self.assertEqual(self.fake_entries(), [])

    def test_clear_add_dirs_and_combine(self):
        dirc = self.root / "c"
        dirc.mkdir()
        real_c = os.path.realpath(str(dirc))
        d1 = self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "--add-dir", str(self.dirB), "ECHO:one"]))
        sid = d1["session_id"]
        d2 = self.parse(self.run_cw(["resume", sid, "--clear-add-dirs", "ECHO:two"]))
        self.assertTrue(d2["ok"], d2)
        self.assertEqual(d2["add_dirs"], [])
        self.assertEqual(self.fake_entries()[-1]["add_dirs"], [])
        meta_path = self.state / "sessions" / f"{sid}.json"
        self.assertEqual(json.loads(meta_path.read_text())["add_dirs"], [])
        d3 = self.parse(self.run_cw(["resume", sid, "ECHO:three"]))
        self.assertEqual(d3["add_dirs"], [])
        before = len(self.fake_entries())
        r = self.run_cw(["resume", sid, "--clear-add-dirs", "--add-dir", str(dirc), "x"])
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.parse(r)["error_code"], "INVALID_ARGS")
        self.assertEqual(len(self.fake_entries()), before)
        d4 = self.parse(self.run_cw(["resume", sid, "--add-dir", str(dirc), "ECHO:four"]))
        self.assertEqual(d4["add_dirs"], [real_c])
        self.assertEqual(json.loads(meta_path.read_text())["add_dirs"], [real_c])

    def test_resume_cwd_equal_saved_add_dir(self):
        real_b = os.path.realpath(str(self.dirB))
        d1 = self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "--add-dir", str(self.dirB), "ECHO:one"]))
        sid = d1["session_id"]
        meta_path = self.state / "sessions" / f"{sid}.json"
        self.assertEqual(json.loads(meta_path.read_text())["add_dirs"], [real_b])
        # temporary --cwd equal to a saved add_dir: effective add_dirs becomes [],
        # but persisted session metadata must keep B.
        d2 = self.parse(self.run_cw(["resume", sid, "--cwd", str(self.dirB), "ECHO:two"]))
        self.assertTrue(d2["ok"], d2)
        self.assertEqual(d2["cwd"], str(self.dirB))
        self.assertEqual(d2["original_cwd"], str(self.dirA))
        self.assertEqual(d2["add_dirs"], [])
        self.assertEqual(self.fake_entries()[-1]["add_dirs"], [])
        self.assertEqual(json.loads(meta_path.read_text())["add_dirs"], [real_b])
        # returning to the default cwd restores B
        d3 = self.parse(self.run_cw(["resume", sid, "ECHO:three"]))
        self.assertTrue(d3["ok"], d3)
        self.assertEqual(d3["cwd"], str(self.dirA))
        self.assertEqual(d3["add_dirs"], [real_b])
        self.assertEqual(self.fake_entries()[-1]["add_dirs"], [real_b])
        self.assertEqual(json.loads(meta_path.read_text())["add_dirs"], [real_b])

    def test_dry_run_rejects_state_regular_file(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("not a directory")
        r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA), "ECHO:x"])
        self.assertEqual(r.returncode, 2)
        d = self.parse(r)
        self.assertEqual(d["error_code"], "AUDIT_ERROR")
        self.assertTrue(d["dry_run"])
        r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:x"])
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.parse(r)["error_code"], "AUDIT_ERROR")
        self.assertEqual(self.fake_entries(), [])

    def test_dry_run_rejects_invalid_state_subdirs(self):
        def strict_json(s):
            def bad(x):
                raise ValueError(f"non-finite JSON constant: {x}")
            return json.loads(s, parse_constant=bad)

        def snapshot(root):
            items = {}

            def rec(p):
                st = os.lstat(p)
                key = str(p)
                if stat.S_ISLNK(st.st_mode):
                    items[key] = ("link", os.readlink(p), stat.S_IMODE(st.st_mode),
                                  st.st_mtime_ns)
                elif stat.S_ISDIR(st.st_mode):
                    items[key] = ("dir", stat.S_IMODE(st.st_mode), st.st_mtime_ns)
                    for name in sorted(os.listdir(p)):
                        rec(os.path.join(p, name))
                else:
                    with open(p, "rb") as f:
                        data = f.read()
                    items[key] = ("file", stat.S_IMODE(st.st_mode), st.st_mtime_ns, data)

            if os.path.lexists(str(root)):
                rec(str(root))
            return items

        for idx, sub in enumerate(("events", "transcripts", "sessions", "locks", "slots")):
            with self.subTest(kind="regular_file", sub=sub):
                st = self.home / f"bad-subdir-file-{idx}"
                st.mkdir(parents=True)
                os.chmod(st, 0o700)
                bad_path = st / sub
                bad_path.write_text("occupied")
                before = snapshot(st)
                env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
                r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA), "ECHO:x"],
                                env_extra=env)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                d = strict_json(r.stdout)
                self.assertFalse(d["ok"])
                self.assertTrue(d["is_error"])
                self.assertTrue(d["dry_run"])
                self.assertEqual(d["error_code"], "AUDIT_ERROR")
                self.assertIn(str(bad_path), d["error"])
                self.assertIn("not a directory", d["error"])
                self.assertEqual(snapshot(st), before)
                self.assertEqual(self.fake_entries(), [])
                r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:x"], env_extra=env)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                d2 = strict_json(r.stdout)
                self.assertFalse(d2["ok"])
                self.assertTrue(d2["is_error"])
                self.assertEqual(d2["error_code"], "AUDIT_ERROR")
                self.assertIn(str(bad_path), d2["error"])
                self.assertEqual(self.fake_entries(), [])
                self.assertEqual(snapshot(st), before)

        with self.subTest(kind="symlink_subdir"):
            st = self.home / "bad-subdir-link"
            st.mkdir()
            os.chmod(st, 0o700)
            bad_path = st / "events"
            os.symlink(str(self.dirA), str(bad_path))
            before = snapshot(st)
            env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
            r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA), "ECHO:x"],
                            env_extra=env)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            d = strict_json(r.stdout)
            self.assertFalse(d["ok"])
            self.assertTrue(d["is_error"])
            self.assertTrue(d["dry_run"])
            self.assertEqual(d["error_code"], "AUDIT_ERROR")
            self.assertIn(str(bad_path), d["error"])
            self.assertIn("symlink", d["error"])
            self.assertEqual(snapshot(st), before)
            self.assertEqual(self.fake_entries(), [])
            r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:x"], env_extra=env)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            d2 = strict_json(r.stdout)
            self.assertEqual(d2["error_code"], "AUDIT_ERROR")
            self.assertIn(str(bad_path), d2["error"])
            self.assertEqual(self.fake_entries(), [])

        with self.subTest(kind="fixed_file_directory"):
            st = self.home / "bad-calls-file"
            st.mkdir()
            os.chmod(st, 0o700)
            bad_path = st / "calls.jsonl"
            bad_path.mkdir()
            before = snapshot(st)
            env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
            r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA), "ECHO:x"],
                            env_extra=env)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            d = strict_json(r.stdout)
            self.assertEqual(d["error_code"], "AUDIT_ERROR")
            self.assertIn(str(bad_path), d["error"])
            self.assertIn("regular file", d["error"])
            self.assertEqual(snapshot(st), before)
            r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:x"], env_extra=env)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            d2 = strict_json(r.stdout)
            self.assertEqual(d2["error_code"], "AUDIT_ERROR")
            self.assertIn(str(bad_path), d2["error"])
            self.assertEqual(self.fake_entries(), [])

        with self.subTest(kind="missing_dirs_dry_run_then_normal"):
            st = self.home / "missing-subdirs"
            st.mkdir()
            os.chmod(st, 0o700)
            before = snapshot(st)
            env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
            r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA), "ECHO:x"],
                            env_extra=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            d = strict_json(r.stdout)
            self.assertTrue(d["ok"])
            self.assertTrue(d["dry_run"])
            self.assertTrue(d["state"]["exists"])
            self.assertEqual(d["state"]["permission_problems"], [])
            self.assertEqual(snapshot(st), before)
            self.assertEqual(self.fake_entries(), [])
            st2 = self.home / "missing-root"
            env2 = {"CLAUDE_WORKER_STATE_DIR": str(st2)}
            r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:created"], env_extra=env2)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            d = strict_json(r.stdout)
            self.assertTrue(d["ok"])
            self.assertEqual(d["result"], "created")
            for name in ("events", "transcripts", "sessions", "locks", "slots"):
                self.assertEqual(stat.S_IMODE((st2 / name).stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((st2 / "calls.jsonl").stat().st_mode), 0o600)

    def test_dry_run_permission_classification(self):
        def strict_json(s):
            def bad(x):
                raise ValueError(f"non-finite JSON constant: {x}")
            return json.loads(s, parse_constant=bad)

        weird = self.home / "state too open 空格-ü"
        weird.mkdir(parents=True)
        os.chmod(weird, 0o755)
        env = {"CLAUDE_WORKER_STATE_DIR": str(weird)}
        r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA), "ECHO:x"], env_extra=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = strict_json(r.stdout)
        self.assertTrue(d["ok"])
        self.assertTrue(d["dry_run"])
        self.assertTrue(d["state"]["exists"])
        self.assertTrue(any("too open" in p and str(weird) in p
                            for p in d["state"]["permission_problems"]))
        self.assertEqual(stat.S_IMODE(weird.stat().st_mode), 0o755)
        self.assertEqual(sorted(x.name for x in weird.iterdir()), [])
        self.assertEqual(self.fake_entries(), [])

        evil = weird / "evil-link"
        os.symlink(str(self.dirA), str(evil))
        before_mode = stat.S_IMODE(weird.stat().st_mode)
        r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA), "ECHO:x"], env_extra=env)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        d = strict_json(r.stdout)
        self.assertFalse(d["ok"])
        self.assertTrue(d["is_error"])
        self.assertTrue(d["dry_run"])
        self.assertEqual(d["error_code"], "AUDIT_ERROR")
        self.assertIn("symlink", d["error"])
        self.assertIn(str(evil), d["error"])
        self.assertEqual(stat.S_IMODE(weird.stat().st_mode), before_mode)
        self.assertEqual(self.fake_entries(), [])

        m = load_module(self.home, state=weird)
        inspected = m.inspect_state_tree()
        self.assertTrue(any(x["code"] == "symlink" for x in inspected["errors"]))
        self.assertTrue(any(x["code"] == "permissions_too_open" for x in inspected["warnings"]))
        self.assertTrue(all(x["severity"] == "error" for x in inspected["errors"]))
        self.assertTrue(all(x["severity"] == "warning" for x in inspected["warnings"]))

        r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:x"], env_extra=env)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        d2 = strict_json(r.stdout)
        self.assertEqual(d2["error_code"], "AUDIT_ERROR")
        self.assertIn(str(evil), d2["error"])
        self.assertEqual(self.fake_entries(), [])

        # fatal problem without any permission warning, despite path containing "too open"
        st2 = self.home / "perm-too open-no-warning"
        st2.mkdir()
        os.chmod(st2, 0o700)
        link2 = st2 / "link"
        os.symlink(str(self.dirA), str(link2))
        env2 = {"CLAUDE_WORKER_STATE_DIR": str(st2)}
        r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA), "ECHO:x"], env_extra=env2)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        d = strict_json(r.stdout)
        self.assertEqual(d["error_code"], "AUDIT_ERROR")
        self.assertIn("symlink", d["error"])
        self.assertIn(str(link2), d["error"])
        self.assertEqual(self.fake_entries(), [])
        r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:x"], env_extra=env2)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(strict_json(r.stdout)["error_code"], "AUDIT_ERROR")
        self.assertEqual(self.fake_entries(), [])

        # clean tree whose path contains "too open": no false warnings or errors
        st3 = self.home / "fine too open"
        st3.mkdir()
        os.chmod(st3, 0o700)
        env3 = {"CLAUDE_WORKER_STATE_DIR": str(st3)}
        r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA), "ECHO:x"], env_extra=env3)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = strict_json(r.stdout)
        self.assertTrue(d["ok"])
        self.assertEqual(d["state"]["permission_problems"], [])
        self.assertEqual(self.fake_entries(), [])

    def test_config_numeric_overflow(self):
        def strict_json(s):
            def bad(x):
                raise ValueError(f"non-finite JSON constant: {x}")
            return json.loads(s, parse_constant=bad)

        base = f'allowed_roots = ["{self.root}"]\nbinary = "{FAKE}"\n'
        for key in ("queue_timeout_s", "total_timeout_s", "stall_timeout_s",
                    "default_budget_usd", "events_total_cap_mb",
                    "transcripts_total_cap_mb", "calls_index_cap_mb",
                    "session_events_cap_mb", "transcript_max_mb"):
            with self.subTest(kind="overflow", key=key):
                self.cfg_path.write_text(base + f"{key} = 1.0e999\n", encoding="utf-8")
                r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA), "ECHO:x"])
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                d = strict_json(r.stdout)
                self.assertFalse(d["ok"])
                self.assertTrue(d["is_error"])
                self.assertTrue(d["dry_run"])
                self.assertEqual(d["error_code"], "INVALID_CONFIG")
                self.assertIn(key, d["error"])
                self.assertIn("line 3", d["error"])
                self.assertIn("finite", d["error"])
                self.assertEqual(self.fake_entries(), [])
                self.assertFalse(self.state.exists())

        extra_cases = {
            "nan_text": (base + "total_timeout_s = nan\n", "total_timeout_s", "line 3"),
            "inf_text": (base + "stall_timeout_s = inf\n", "stall_timeout_s", "line 3"),
            "quoted_nan": (base + 'stall_timeout_s = "nan"\n', "stall_timeout_s", "line 3"),
            "bool_numeric": (base + "total_timeout_s = true\n", "total_timeout_s", "line 3"),
            "huge_int_num": (base + "total_timeout_s = " + "9" * 400 + "\n",
                             "total_timeout_s", "line 3"),
            "huge_int_parse": (base + "queue_timeout_s = " + "9" * 5000 + "\n",
                               "queue_timeout_s", "line 3"),
            "huge_int_key": (base + "max_concurrent = " + "9" * 400 + "\n",
                             "max_concurrent", "line 3"),
        }
        for name, (text, key, line) in extra_cases.items():
            with self.subTest(kind=name):
                self.cfg_path.write_text(text, encoding="utf-8")
                r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA), "ECHO:x"])
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                d = strict_json(r.stdout)
                self.assertFalse(d["ok"])
                self.assertTrue(d["is_error"])
                self.assertEqual(d["error_code"], "INVALID_CONFIG")
                self.assertIn(key, d["error"])
                self.assertIn(line, d["error"])
                self.assertEqual(self.fake_entries(), [])
                self.assertFalse(self.state.exists())

        self.write_config(total_timeout_s="5.5", queue_timeout_s="3",
                          default_budget_usd="1.25")
        r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA), "ECHO:x"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = strict_json(r.stdout)
        self.assertTrue(d["ok"])
        self.assertEqual(d["would_run"]["total_timeout_s"], 5.5)
        self.assertEqual(d["would_run"]["budget_usd"], 1.25)
        self.assertEqual(self.fake_entries(), [])

        self.write_config()
        r = self.run_cw(["run", "--cwd", str(self.dirA), "MODE_BADNUM"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = strict_json(r.stdout)
        self.assertTrue(d["ok"])
        self.assertEqual(d["result"], "OK")
        self.assertIsNone(d["total_cost_usd"])
        self.assertIsNone(d["usage"]["input_tokens"])
        recs = [strict_json(x) for x in
                (self.state / "calls.jsonl").read_text().splitlines() if x.strip()]
        self.assertEqual(len(recs), 1)
        self.assertTrue(recs[0]["ok"])
        self.assertIsNone(recs[0]["total_cost_usd"])
        for line in Path(d["events"]).read_text().splitlines():
            strict_json(line)

    def test_nonfinite_and_negative_cli_values(self):
        def strict_json(s):
            def bad(x):
                raise ValueError(f"non-finite JSON constant: {x}")
            return json.loads(s, parse_constant=bad)
        for extra in (["--timeout", "-1"], ["--stall-timeout", "0"],
                      ["--budget", "-5"], ["--budget", "nan"],
                      ["--stall-timeout", "inf"]):
            with self.subTest(extra=extra):
                r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA)] + extra + ["ECHO:x"])
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                d = strict_json(r.stdout)
                self.assertFalse(d["ok"])
                self.assertEqual(d["error_code"], "INVALID_ARGS")
                self.assertTrue(d["dry_run"])
        r = self.run_cw(["run", "--cwd", str(self.dirA), "--timeout", "-1", "ECHO:x"])
        self.assertEqual(r.returncode, 2)
        d = strict_json(r.stdout)
        self.assertEqual(d["error_code"], "INVALID_ARGS")
        self.assertEqual(self.fake_entries(), [])

    def test_auth_env_forwarding_isolated(self):
        r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:x"],
                        env_extra={"ANTHROPIC_AUTH_TOKEN": "simulated-auth-token-2"})
        self.assertEqual(r.returncode, 0, r.stderr)
        d = self.parse(r)
        self.assertTrue(d["ok"])
        self.assertTrue(self.fake_entries()[-1]["has_auth_env"])

    def test_list_multiline_caller(self):
        self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "--caller", "team\ncase", "ECHO:one"]))
        self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "--caller", "other", "ECHO:two"]))
        lines = self.run_cw(["list", "--limit", "10"]).stdout.strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("team case", lines[0])
        self.assertTrue(all("\n" not in x for x in lines))

    def test_list_single_line_and_show_add_dirs(self):
        d1 = self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "--add-dir", str(self.dirB), "line1\nline2"]))
        self.assertTrue(d1["ok"], d1)
        self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:two"]))
        lines = self.run_cw(["list", "--limit", "10"]).stdout.strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(all("\n" not in x for x in lines))
        self.assertIn("line1 line2", lines[0])
        st = self.run_cw(["show", d1["session_id"], "--text"]).stdout
        self.assertIn("add_dirs=", st)
        self.assertIn(os.path.realpath(str(self.dirB)), st)

    def test_slow_tool_not_stalled(self):
        r = self.run_cw(["run", "--cwd", str(self.dirA), "--stall-timeout", "0.5",
                         "--timeout", "10", "MODE_SLOW_TOOL:1.2"])
        d = self.parse(r)
        self.assertEqual(r.returncode, 0, d)
        self.assertTrue(d["ok"], d)
        self.assertEqual(d["result"], "OK")
        self.assertIsNone(d["error_code"])
        self.assertGreaterEqual(d["duration_s"], 1.0)

    def test_tool_hang_ends_with_total_timeout(self):
        r = self.run_cw(["run", "--cwd", str(self.dirA), "--stall-timeout", "0.5",
                         "--timeout", "1.0", "MODE_TOOL_HANG:30"])
        d = self.parse(r)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(d["error_code"], "TOTAL_TIMEOUT")
        self.assertEqual(d["timeout"], "total")
        self.assert_pid_dead(self.fake_entries()[0]["pid"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "PDEATHSIG is Linux-only")
    def test_sigkill_parent_kills_child(self):
        p = self.popen_cw(["run", "--cwd", str(self.dirA), "MODE_SILENT:20"])
        deadline = time.time() + 4
        while time.time() < deadline and not self.fake_entries():
            time.sleep(0.05)
        self.assertTrue(self.fake_entries(), "fake never started")
        fake_pid = self.fake_entries()[0]["pid"]
        time.sleep(0.2)  # let fake reach silent sleep
        t0 = time.time()
        p.kill()
        p.wait(timeout=5)
        for f in (p.stdout, p.stderr):
            try:
                f.close()
            except Exception:
                pass
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if not self._pid_alive(fake_pid):
                break
            time.sleep(0.05)
        else:
            self.fail(f"fake child pid {fake_pid} still alive after wrapper SIGKILL")
        self.assertLess(time.time() - t0, 2.5)

    def test_session_id_mismatch(self):
        d1 = self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:one"]))
        sid = d1["session_id"]
        r = self.run_cw(["resume", sid, "MODE_MISMATCH hello"])
        d = self.parse(r)
        self.assertEqual(r.returncode, 1)
        self.assertFalse(d["ok"])
        self.assertEqual(d["error_code"], "SESSION_ID_MISMATCH")
        self.assertEqual(d["resume_of"], sid)
        self.assertNotEqual(d["session_id"], sid)  # actual id exposed, not masked
        self.assertIn("mismatch", d["error"])

    def test_result_missing_and_model_error(self):
        r = self.run_cw(["run", "--cwd", str(self.dirA), "MODE_NO_RESULT"])
        d = self.parse(r)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(d["error_code"], "RESULT_MISMATCH")
        self.assertFalse(d["ok"])
        r = self.run_cw(["run", "--cwd", str(self.dirA), "MODE_ERROR"])
        d = self.parse(r)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(d["error_code"], "MODEL_ERROR")
        self.assertTrue(d["is_error"])
        self.assertEqual(d["result"], "boom")

    def test_total_timeout_kills_process(self):
        r = self.run_cw(["run", "--cwd", str(self.dirA), "--timeout", "0.6",
                         "--stall-timeout", "10", "MODE_SLEEP:30"])
        d = self.parse(r)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(d["error_code"], "TOTAL_TIMEOUT")
        self.assertEqual(d["timeout"], "total")
        self.assertLess(d["duration_s"], 5)
        pid = self.fake_entries()[0]["pid"]
        self.assert_pid_dead(pid)

    def test_stall_timeout_ignores_heartbeat(self):
        r = self.run_cw(["run", "--cwd", str(self.dirA), "--timeout", "10",
                         "--stall-timeout", "0.8", "MODE_HEARTBEAT:30"])
        d = self.parse(r)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(d["error_code"], "STALL_TIMEOUT")
        self.assertEqual(d["timeout"], "stall")
        self.assertLess(d["duration_s"], 4)
        pid = self.fake_entries()[0]["pid"]
        self.assert_pid_dead(pid)

    def test_raw_noise_does_not_reset_stall(self):
        r = self.run_cw(["run", "--cwd", str(self.dirA), "--timeout", "10",
                         "--stall-timeout", "0.8", "MODE_RAWNOISE:30"])
        d = self.parse(r)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(d["error_code"], "STALL_TIMEOUT")
        self.assertIn("raw_stdout", Path(d["events"]).read_text())
        self.assert_pid_dead(self.fake_entries()[0]["pid"])

    def test_delta_progress_prevents_stall(self):
        r = self.run_cw(["run", "--cwd", str(self.dirA), "--timeout", "10",
                         "--stall-timeout", "0.8", "MODE_DELTA:1.5"])
        d = self.parse(r)
        self.assertEqual(r.returncode, 0, d)
        self.assertTrue(d["ok"])

    def _pid_alive(self, pid):
        try:
            with open(f"/proc/{pid}/stat", "r") as fh:
                data = fh.read()
            state = data.rsplit(")", 1)[1].split()[0]
            if state == "Z":
                return False
            return True
        except FileNotFoundError:
            return False
        except OSError:
            pass
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

    def assert_pid_dead(self, pid):
        deadline = time.time() + 3
        while time.time() < deadline:
            if not self._pid_alive(pid):
                return
            time.sleep(0.05)
        self.fail(f"fake child pid {pid} still alive (zombie/orphan)")

    def test_queue_timeout(self):
        self.write_config(max_concurrent=1, queue_timeout_s=0.3)
        p = self.popen_cw(["run", "--cwd", str(self.dirA), "MODE_SLEEP:1.5"])
        # wait until first worker holds the slot
        deadline = time.time() + 3
        while time.time() < deadline and not self.fake_entries():
            time.sleep(0.05)
        r2 = self.run_cw(["run", "--cwd", str(self.dirA), "--caller", "second", "ECHO:x"])
        self.assertEqual(r2.returncode, 2)
        d2 = self.parse(r2)
        self.assertEqual(d2["error_code"], "QUEUE_TIMEOUT")
        out, err = p.communicate(timeout=15)
        d1 = json.loads(out)
        self.assertTrue(d1["ok"], d1)

    def test_session_busy_on_concurrent_resume(self):
        d1 = self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:one"]))
        sid = d1["session_id"]
        p = self.popen_cw(["resume", sid, "MODE_SLEEP:1.5"])
        deadline = time.time() + 3
        while time.time() < deadline and len(self.fake_entries()) < 2:
            time.sleep(0.05)
        r2 = self.run_cw(["resume", sid, "ECHO:busy"])
        self.assertEqual(r2.returncode, 2)
        d2 = self.parse(r2)
        self.assertEqual(d2["error_code"], "SESSION_BUSY")
        out, err = p.communicate(timeout=15)
        self.assertTrue(json.loads(out)["ok"])

    def test_parallel_calls_and_unique_transcripts(self):
        # two independent calls concurrently
        ps = [self.popen_cw(["run", "--cwd", str(self.dirA), "--caller", f"p{i}", f"ECHO:PAR_{i}"])
              for i in range(2)]
        outs = []
        for p in ps:
            out, err = p.communicate(timeout=20)
            self.assertEqual(p.returncode, 0, err)
            outs.append(json.loads(out))
        self.assertTrue(all(o["ok"] for o in outs))
        self.assertNotEqual(outs[0]["session_id"], outs[1]["session_id"])
        self.assertNotEqual(outs[0]["call_id"], outs[1]["call_id"])
        self.assertNotEqual(outs[0]["transcript"], outs[1]["transcript"])
        recs = [json.loads(x) for x in (self.state / "calls.jsonl").read_text().splitlines()]
        self.assertEqual(len(recs), 2)
        self.assertEqual({r["call_id"] for r in recs}, {o["call_id"] for o in outs})
        # rapid sequential resumes of one session in likely same second -> unique html names
        sid = outs[0]["session_id"]
        rs = [self.parse(self.run_cw(["resume", sid, "ECHO:r1"])),
              self.parse(self.run_cw(["resume", sid, "ECHO:r2"]))]
        trs = {r["transcript"] for r in rs}
        self.assertEqual(len(trs), 2)
        self.assertTrue(all(t and Path(t).is_file() for t in trs))
        for t in trs:
            self.assertIn(sid, Path(t).name)

    def test_signal_cleanup(self):
        p = self.popen_cw(["run", "--cwd", str(self.dirA), "MODE_SLEEP:20"])
        deadline = time.time() + 4
        while time.time() < deadline and not self.fake_entries():
            time.sleep(0.05)
        self.assertTrue(self.fake_entries(), "fake never started")
        fake_pid = self.fake_entries()[0]["pid"]
        time.sleep(0.3)
        p.send_signal(signal.SIGTERM)
        out, err = p.communicate(timeout=10)
        d = json.loads(out)
        self.assertEqual(d["error_code"], "INTERRUPTED")
        self.assertFalse(d["ok"])
        self.assertFalse(d["audit_ok"])
        self.assertIn("interrupted", d["audit_error"])
        self.assert_pid_dead(fake_pid)
        recs = [json.loads(x) for x in (self.state / "calls.jsonl").read_text().splitlines()]
        self.assertFalse(recs[-1]["audit_ok"])
        self.assertTrue(recs[-1]["audit_warnings"])

    def test_audit_permissions_fixed_and_symlink_refused(self):
        # pre-existing permissive state files should be hardened
        (self.state / "events").mkdir(parents=True, exist_ok=True)
        f = self.state / "calls.jsonl"
        f.write_text("")
        os.chmod(self.state, 0o755)
        os.chmod(self.state / "events", 0o755)
        os.chmod(f, 0o644)
        r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:ok"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.state / "events").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        # symlink inside state dir -> AUDIT_ERROR, external target untouched
        ext = self.outside / "extfile"
        ext.write_text("keep")
        os.chmod(ext, 0o644)
        os.symlink(str(ext), str(self.state / "evil_link"))
        r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:no"])
        self.assertEqual(r.returncode, 2)
        d = self.parse(r)
        self.assertEqual(d["error_code"], "AUDIT_ERROR")
        self.assertEqual(stat.S_IMODE(ext.stat().st_mode), 0o644)

    def test_redaction_and_thinking_hidden(self):
        env_extra = {"MY_API_TOKEN": "supersecretvalue12345"}
        r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:supersecretvalue12345"],
                        env_extra=env_extra)
        d = self.parse(r)
        self.assertTrue(d["ok"], d)
        self.assertNotIn("supersecretvalue12345", d["result"])
        self.assertIn("[REDACTED]", d["result"])
        self.assertNotIn("supersecretvalue12345", Path(d["events"]).read_text())
        self.assertNotIn("supersecretvalue12345", Path(d["transcript"]).read_text())
        r2 = self.run_cw(["run", "--cwd", str(self.dirA), "MODE_THINKING"])
        d2 = self.parse(r2)
        self.assertTrue(d2["ok"], d2)
        self.assertNotIn("SECRET_THINKING_TEXT", Path(d2["events"]).read_text())
        self.assertNotIn("SECRET_THINKING_TEXT", Path(d2["transcript"]).read_text())

    def test_audit_warning_not_silent(self):
        # calls.lock as a directory forces the runtime audit append failure.
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "calls.lock").mkdir()
        r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:x"])
        d = self.parse(r)
        self.assertTrue(d["ok"])  # model task succeeded
        self.assertFalse(d["audit_ok"])
        self.assertIn("calls.jsonl", d["audit_error"])


class TestListShow(Base):
    def test_list_and_show_json_filters_prefix(self):
        d1 = self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "--caller", "codex", "ECHO:one"]))
        sid = d1["session_id"]
        d2 = self.parse(self.run_cw(["resume", sid, "--caller", "codex", "ECHO:two"]))
        d3 = self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "--caller", "other", "MODE_ERROR"]))
        # list json
        r = self.run_cw(["list", "--json", "--limit", "10"])
        self.assertEqual(r.returncode, 0)
        data = json.loads(r.stdout)
        self.assertEqual(data["count"], 3)
        self.assertEqual(len(data["calls"]), 3)
        self.assertEqual(len(self.fake_entries()), 3)
        # filter caller
        data = json.loads(self.run_cw(["list", "--json", "--caller", "codex"]).stdout)
        self.assertEqual(data["count"], 2)
        self.assertTrue(all(c["caller"] == "codex" for c in data["calls"]))
        # filter status failed
        data = json.loads(self.run_cw(["list", "--json", "--status", "failed"]).stdout)
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["calls"][0]["error_code"], "MODEL_ERROR")
        # full output includes full sid + call id
        txt = self.run_cw(["list", "--full", "--limit", "5"]).stdout
        self.assertIn(sid, txt)
        self.assertIn(d1["call_id"], txt)
        # show json
        r = self.run_cw(["show", sid, "--json"])
        self.assertEqual(r.returncode, 0)
        sj = json.loads(r.stdout)
        self.assertEqual(sj["session_id"], sid)
        self.assertEqual(len(sj["calls"]), 2)
        self.assertEqual(sj["meta"]["original_cwd"], str(self.dirA))
        self.assertTrue(sj["transcripts"])
        self.assertEqual(sj["results"], ["one", "two"])
        # prefix lookup
        self.assertEqual(json.loads(self.run_cw(["show", sid[:8], "--json"]).stdout)["session_id"], sid)
        # paths
        rp = self.run_cw(["show", sid, "--paths"])
        self.assertEqual(rp.returncode, 0)
        self.assertIn("transcript:", rp.stdout)
        self.assertIn(sid, rp.stdout)
        # text shows both calls
        rt = self.run_cw(["show", sid, "--text"])
        self.assertIn("调用 1", rt.stdout)
        self.assertIn("调用 2", rt.stdout)
        self.assertIn("one", rt.stdout)
        self.assertIn("two", rt.stdout)
        # invalid + not found + ambiguous
        r = self.run_cw(["show", "../etc", "--json"])
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads(r.stdout)["error_code"], "INVALID_SESSION")
        r = self.run_cw(["show", "deadbeef-dead-beef-dead-beefdeadbeef", "--json"])
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads(r.stdout)["error_code"], "SESSION_NOT_FOUND")
        # ambiguous prefix: synthesize two sids sharing prefix
        for tail in ("1111-0000-0000-000000000001", "2222-0000-0000-000000000002"):
            s = f"abcdabcd-{tail}"
            (self.state / "events" / f"{s}.jsonl").write_text("")
        r = self.run_cw(["show", "abcdabcd", "--json"])
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads(r.stdout)["error_code"], "SESSION_AMBIGUOUS")


class TestDoctor(Base):
    def test_doctor_json_pass_and_checks(self):
        self.make_skills()
        r = self.run_cw(["doctor", "--no-probe", "--json"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual(d["overall"], "PASS")
        names = {c["name"]: c["status"] for c in d["checks"]}
        self.assertEqual(names["python"], "PASS")
        self.assertEqual(names["config"], "PASS")
        self.assertEqual(names["binary"], "PASS")
        self.assertEqual(names["cli_flags"], "PASS")
        self.assertEqual(names["state_permissions"], "PASS")
        self.assertEqual(names["readonly_default"], "PASS")
        self.assertEqual(names["skill_consistency"], "PASS")
        self.assertEqual(names["codex_openai_yaml"], "PASS")
        # probe (fake returns OK with full fields)
        r = self.run_cw(["doctor", "--json"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual(d["overall"], "PASS")
        self.assertEqual(d["probe"]["status"], "PASS")
        self.assertEqual(d["probe"]["model"], "fake-model")
        names = {c["name"]: c["status"] for c in d["checks"]}
        self.assertEqual(names["probe"], "PASS")
        self.assertEqual(names["model"], "PASS")
        # probe invocation used no tools
        fe = self.fake_entries()[-1]
        self.assertIn("--no-session-persistence", fe["argv"])
        self.assertEqual(fe["tools"], [])

    def test_doctor_bad_config_calls_commands(self):
        self.cfg_path.write_text('allow_write = "false"\n')
        r = self.run_cw(["doctor", "--json", "--no-probe"])
        self.assertEqual(r.returncode, 1)
        d = json.loads(r.stdout)
        self.assertEqual(d["overall"], "FAIL")
        cfg_check = [c for c in d["checks"] if c["name"] == "config"][0]
        self.assertEqual(cfg_check["status"], "FAIL")
        self.assertIn("line 1", cfg_check["message"])
        self.assertIn("boolean", cfg_check["message"])
        r = self.run_cw(["run", "--cwd", str(self.dirA), "hi"])
        self.assertEqual(r.returncode, 2)
        d = self.parse(r)
        self.assertEqual(d["error_code"], "INVALID_CONFIG")

    def test_doctor_probe_anomaly_fails(self):
        self.make_skills()
        r = self.run_cw(["doctor", "--json"], env_extra={"FAKE_CLAUDE_BAD": "result"})
        self.assertEqual(r.returncode, 1)
        d = json.loads(r.stdout)
        self.assertEqual(d["overall"], "FAIL")
        probe = [c for c in d["checks"] if c["name"] == "probe"][0]
        self.assertEqual(probe["status"], "FAIL")
        self.assertIn("expected 'OK'", probe["message"])

    def test_doctor_skill_inconsistency_warns(self):
        self.make_skills()
        p = self.home / ".claude/skills/claude-worker/SKILL.md"
        p.write_text(p.read_text() + "\nextra line\n")
        r = self.run_cw(["doctor", "--no-probe", "--json"])
        d = json.loads(r.stdout)
        sc = [c for c in d["checks"] if c["name"] == "skill_consistency"][0]
        self.assertEqual(sc["status"], "WARN")
        self.assertEqual(d["overall"], "WARN")
        self.assertEqual(r.returncode, 0)

    def test_doctor_invalid_timeout(self):
        def strict_json(s):
            def bad(x):
                raise ValueError(f"non-finite JSON constant: {x}")
            return json.loads(s, parse_constant=bad)

        for value in ("-1", "0", "nan", "inf", "-inf", "1e999"):
            with self.subTest(invalid=value):
                r = self.run_cw(["doctor", "--json", "--timeout", value])
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                d = strict_json(r.stdout)
                self.assertFalse(d["ok"])
                self.assertTrue(d["is_error"])
                self.assertEqual(d["error_code"], "INVALID_ARGS")
                self.assertIn("--timeout", d["error"])
                self.assertEqual(self.fake_entries(), [])
                self.assertFalse(self.state.exists())

                r = self.run_cw(["doctor", "--no-probe", "--json", "--timeout", value])
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                d = strict_json(r.stdout)
                self.assertEqual(d["error_code"], "INVALID_ARGS")
                self.assertIn("--timeout", d["error"])
                self.assertEqual(self.fake_entries(), [])
                self.assertFalse(self.state.exists())

                r = self.run_cw(["doctor", "--no-probe", "--timeout", value])
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertEqual(r.stdout.strip(), "")
                self.assertIn("--timeout", r.stderr)
                self.assertEqual(self.fake_entries(), [])
                self.assertFalse(self.state.exists())

        self.make_skills()
        for value in ("0.5", "10"):
            with self.subTest(valid=value):
                r = self.run_cw(["doctor", "--no-probe", "--json", "--timeout", value])
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                d = strict_json(r.stdout)
                self.assertEqual(d["overall"], "PASS")
                names = {c["name"]: c["status"] for c in d["checks"]}
                self.assertEqual(names["config"], "PASS")
                self.assertEqual(names["binary"], "PASS")
                self.assertEqual(names["cli_flags"], "PASS")
                self.assertEqual(names["state_permissions"], "PASS")
                self.assertEqual(names["probe"], "PASS")
                probe = [c for c in d["checks"] if c["name"] == "probe"][0]
                self.assertIn("skipped", probe["message"])
                self.assertNotIn("probe", d)
                for entry in self.fake_entries():
                    self.assertIn(entry.get("mode"), ("version", "help"))
        r = self.run_cw(["doctor", "--no-probe", "--timeout", "10"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("doctor: PASS", r.stdout)
        for entry in self.fake_entries():
            self.assertIn(entry.get("mode"), ("version", "help"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
