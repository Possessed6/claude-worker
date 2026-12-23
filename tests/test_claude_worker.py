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
REAL_REFS = REPO / "references"

_MOD_COUNTER = [0]


def _first_lone_surrogate(value):
    stack = [value]
    while stack:
        cur = stack.pop()
        if isinstance(cur, str):
            try:
                cur.encode("utf-8")
            except UnicodeEncodeError:
                for ch in cur:
                    if 0xD800 <= ord(ch) <= 0xDFFF:
                        return ord(ch)
        elif isinstance(cur, dict):
            stack.extend(cur.keys())
            stack.extend(cur.values())
        elif isinstance(cur, (list, tuple)):
            stack.extend(cur)
    return None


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

    def atomic_write(self, path, text=None, data=None):
        path = Path(path)
        tmp = path.with_name(path.name + ".tmp")
        if data is not None:
            tmp.write_bytes(data)
        else:
            tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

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
            ref_dir = p.parent / "references"
            ref_dir.mkdir(parents=True, exist_ok=True)
            for rf in sorted(REAL_REFS.glob("*.md")):
                ref_dir.joinpath(rf.name).write_bytes(rf.read_bytes())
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

    def test_save_session_meta_refuses_contradictory_identity(self):
        m = load_module(self.home, state=self.home / "st_meta_refuse")
        st = m.STATE_DIR
        (st / "sessions").mkdir(parents=True)
        sid = "12121212-1111-2222-3333-444444444444"
        other = "21212121-1111-2222-3333-444444444444"
        mp = st / "sessions" / f"{sid}.json"
        mp.write_text(json.dumps({
            "session_id": other, "original_cwd": str(self.dirA),
            "call_ids": ["x"]}), encoding="utf-8")
        before = mp.read_bytes()
        with self.assertRaises(m.WorkerError) as cm:
            m.save_session_meta(sid, str(self.dirB), call_id="new")
        self.assertEqual(cm.exception.code, "AUDIT_ERROR")
        self.assertIn("refusing to overwrite", cm.exception.message)
        self.assertEqual(mp.read_bytes(), before)

    def test_event_writer_flock_failure_fails_closed(self):
        st = self.home / "st_flock"
        m = load_module(self.home, state=st)
        sid = "78787878-1111-2222-3333-444444444444"
        (st / "events").mkdir(parents=True)
        evp = st / "events" / f"{sid}.jsonl"
        original = b'{"type":"init","session_id":"' + sid.encode() + b'"}'
        evp.write_bytes(original)
        with mock.patch.object(m.fcntl, "flock",
                               side_effect=OSError("simulated lock failure")):
            w = m.EventWriter(dict(m.DEFAULT_CONFIG), sid=sid, call_id="cid")
            w.write('{"type":"result","result":"x"}', sid_hint=sid)
            self.assertIsNone(w.fh)
            self.assertIn("cannot lock events file", w.last_error or "")
            self.assertEqual(w.boundary_warnings, [])
            self.assertEqual(evp.read_bytes(), original)
            w.close()
            self.assertEqual(evp.read_bytes(), original)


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

    def test_session_meta_identity_contradiction(self):
        st = self.home / "state_meta_bad"
        (st / "events").mkdir(parents=True)
        (st / "sessions").mkdir()
        sid = "11111111-aaaa-bbbb-cccc-dddddddddddd"
        other = "22222222-aaaa-bbbb-cccc-dddddddddddd"
        evp = st / "events" / f"{sid}.jsonl"
        evp.write_text(json.dumps({
            "type": "system", "subtype": "init", "cwd": str(self.dirA),
            "session_id": sid, "tools": []}) + "\n", encoding="utf-8")
        mp = st / "sessions" / f"{sid}.json"
        mp.write_text(json.dumps({
            "session_id": other, "original_cwd": str(self.dirB),
            "created": "x", "updated": "y", "call_ids": ["othercid"],
            "add_dirs": [str(self.dirB)]}), encoding="utf-8")
        meta_before = mp.read_bytes()
        ev_before = evp.read_bytes()
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        r = self.run_cw(["resume", sid, "ECHO:shouldnotrun"], env_extra=env,
                        cwd=self.dirA)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        d = self.parse(r)
        self.assertEqual(d["error_code"], "AUDIT_ERROR")
        self.assertIn("session metadata", d["error"])
        self.assertIn("session_id", d["error"])
        self.assertEqual(self.fake_entries(), [])
        self.assertEqual(mp.read_bytes(), meta_before)
        self.assertEqual(evp.read_bytes(), ev_before)
        self.assertFalse((st / "calls.jsonl").exists())
        # explicit --cwd must not bypass identity validation
        r2 = self.run_cw(["resume", sid, "--cwd", str(self.dirA), "ECHO:no"],
                         env_extra=env, cwd=self.dirA)
        self.assertEqual(r2.returncode, 2, r2.stdout + r2.stderr)
        self.assertEqual(self.parse(r2)["error_code"], "AUDIT_ERROR")
        self.assertEqual(self.fake_entries(), [])
        self.assertEqual(mp.read_bytes(), meta_before)
        # show must not expose the contradictory metadata and must diagnose it
        rs = self.run_cw(["show", sid, "--json"], env_extra=env)
        self.assertEqual(rs.returncode, 0, rs.stderr)
        sj = json.loads(rs.stdout)
        self.assertIsNone(sj["meta"])
        self.assertTrue(any(x["kind"] == "session_meta_invalid"
                            and str(mp) in x["file"]
                            for x in sj.get("diagnostics", [])))
        rt = self.run_cw(["show", sid, "--text"], env_extra=env)
        self.assertEqual(rt.returncode, 0, rt.stderr)
        self.assertNotIn("原始工作目录:", rt.stdout)
        self.assertIn("audit warning", rt.stderr)
        # even marked results are not trusted while meta identity is contradictory
        (st / "calls.jsonl").write_text(json.dumps({
            "call_id": "c1", "caller": "x", "cwd": str(self.dirA),
            "task": "T", "session_id": sid, "ok": True,
            "is_error": False, "result_chars": 5}) + "\n", encoding="utf-8")
        with open(evp, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "type": "result", "is_error": False, "result": "rmeta",
                "session_id": sid, "_claude_worker_call_id": "c1"}) + "\n")
        rs2 = self.run_cw(["show", sid, "--json"], env_extra=env)
        sj2 = json.loads(rs2.stdout)
        self.assertIsNone(sj2["meta"])
        self.assertEqual(sj2["call_results"][0]["status"], "uncertain")
        self.assertEqual(sj2["results"], ["rmeta"])
        self.assertEqual(len(sj2["unassigned_results"]), 1)
        self.assertTrue(any(x["kind"] == "session_meta_invalid"
                            for x in sj2["diagnostics"]))
        # malformed metadata also fails closed and is not overwritten
        mp.write_text("{not json", encoding="utf-8")
        r3 = self.run_cw(["resume", sid, "ECHO:no2"], env_extra=env)
        self.assertEqual(r3.returncode, 2, r3.stdout + r3.stderr)
        self.assertEqual(self.parse(r3)["error_code"], "AUDIT_ERROR")
        self.assertEqual(mp.read_text(encoding="utf-8"), "{not json")
        self.assertEqual(self.fake_entries(), [])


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


class TestAuditUnicodeAndAlignment(Base):
    @staticmethod
    def strict_json(text):
        def bad(x):
            raise ValueError(f"non-finite JSON constant: {x}")
        return json.loads(text, parse_constant=bad)

    @staticmethod
    def physical_records(path):
        raw = Path(path).read_text(encoding="utf-8")
        return [x for x in raw.split("\n") if x != ""]

    def test_jsonl_unicode_line_separators(self):
        for idx, sep in enumerate(("\u2028", "\u2029", "\u0085")):
            with self.subTest(sep=f"U+{ord(sep):04X}"):
                st = self.home / f"state_unicode_{idx}"
                env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
                task1 = f"ECHO:first{sep}note"
                caller1 = f"caller-a{sep}seg"
                r1 = self.run_cw(["run", "--cwd", str(self.dirA), "--caller", caller1, task1],
                                 env_extra=env)
                self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
                d1 = self.strict_json(r1.stdout)
                self.assertTrue(d1["ok"])
                sid = d1["session_id"]
                task2 = f"ECHO:second{sep}tail"
                caller2 = f"caller-b{sep}seg"
                r2 = self.run_cw(["resume", sid, "--caller", caller2, task2], env_extra=env)
                self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
                self.assertTrue(self.strict_json(r2.stdout)["ok"])

                idx_path = st / "calls.jsonl"
                phys = self.physical_records(idx_path)
                self.assertEqual(len(phys), 2)
                parsed_phys = [self.strict_json(x) for x in phys]
                self.assertEqual([x["task"] for x in parsed_phys], [task1, task2])
                self.assertEqual([x["caller"] for x in parsed_phys], [caller1, caller2])

                r_list = self.run_cw(["list", "--json", "--limit", "10"], env_extra=env)
                self.assertEqual(r_list.returncode, 0, r_list.stderr)
                lj = self.strict_json(r_list.stdout)
                self.assertEqual(lj["count"], 2)
                self.assertEqual(len(lj["calls"]), 2)
                self.assertEqual([x["task"] for x in lj["calls"]], [task1, task2])
                self.assertEqual([x["caller"] for x in lj["calls"]], [caller1, caller2])

                r_lt = self.run_cw(["list", "--limit", "10"], env_extra=env)
                self.assertEqual(r_lt.returncode, 0, r_lt.stderr)
                lines = [x for x in r_lt.stdout.split("\n") if x.strip()]
                self.assertEqual(len(lines), 2)
                self.assertTrue(all(sep not in line for line in lines))
                self.assertIn("first", lines[0])
                self.assertIn("second", lines[1])

                r_show = self.run_cw(["show", sid, "--json"], env_extra=env)
                self.assertEqual(r_show.returncode, 0, r_show.stderr)
                sj = self.strict_json(r_show.stdout)
                self.assertEqual(len(sj["calls"]), 2)
                self.assertEqual([x["task"] for x in sj["calls"]], [task1, task2])
                self.assertEqual([x["caller"] for x in sj["calls"]], [caller1, caller2])
                self.assertEqual(sj["results"], ["first", "second"])
                self.assertEqual([x["status"] for x in sj["call_results"]],
                                 ["matched", "matched"])
                r_st = self.run_cw(["show", sid, "--text"], env_extra=env)
                self.assertIn(task1, r_st.stdout)
                self.assertIn(task2, r_st.stdout)
                self.assertIn("result: first", r_st.stdout)
                self.assertIn("result: second", r_st.stdout)

    def test_show_unicode_result_preserved(self):
        st = self.home / "state_unicode_results"
        evdir = st / "events"
        evdir.mkdir(parents=True)
        for idx, sep in enumerate(("\u2028", "\u2029", "\u0085")):
            with self.subTest(sep=f"U+{ord(sep):04X}"):
                sid = f"aaaaaaaa-bbbb-cccc-dddd-00000000000{idx}"
                result = (f"历史{sep}结果😀\\n\\t literal-backslash\\path{sep}")
                result += "换行\n制表\t结束"
                init = {"type": "system", "subtype": "init", "cwd": str(self.dirA),
                        "session_id": sid, "tools": ["Glob", "Grep", "Read"]}
                res = {"type": "result", "subtype": "success", "is_error": False,
                       "result": result, "session_id": sid,
                       "usage": {"input_tokens": 1, "output_tokens": 2},
                       "total_cost_usd": 0.001, "num_turns": 1}
                ev_path = evdir / f"{sid}.jsonl"
                raw = (json.dumps(init, ensure_ascii=False) + "\n"
                       + json.dumps(res, ensure_ascii=False) + "\n")
                self.assertEqual(len([x for x in raw.split("\n") if x]), 2)
                ev_path.write_text(raw, encoding="utf-8")
                env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
                rj = self.run_cw(["show", sid, "--json"], env_extra=env)
                self.assertEqual(rj.returncode, 0, rj.stderr)
                sj = self.strict_json(rj.stdout)
                self.assertEqual(sj["results"], [result])
                self.assertEqual(sj["unassigned_results"][0]["result"], result)
                self.assertIn("无法确认", sj["unassigned_results"][0]["reason"])
                rt = self.run_cw(["show", sid, "--text"], env_extra=env)
                self.assertEqual(rt.returncode, 0, rt.stderr)
                self.assertIn(result, rt.stdout)
                self.assertIn("无法确认归属", rt.stdout)

    def test_show_call_result_alignment(self):
        tasks = ["ECHO:alpha\u2028tail", "ECHO:beta\u2029tail",
                 "ECHO:gamma\u0085tail"]
        expected = ["alpha", "beta", "gamma"]
        d1 = self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "--caller", "split-1",
                                     tasks[0]]))
        sid = d1["session_id"]
        self.parse(self.run_cw(["resume", sid, "--caller", "split-2", tasks[1]]))
        self.parse(self.run_cw(["resume", sid, "--caller", "split-3", tasks[2]]))
        self.assertEqual(len(self.physical_records(self.state / "calls.jsonl")), 3)
        self.assertEqual(self.strict_json(
            self.run_cw(["list", "--json", "--limit", "10"]).stdout)["count"], 3)
        sj = self.strict_json(self.run_cw(["show", sid, "--json"]).stdout)
        self.assertEqual([x["task"] for x in sj["calls"]], tasks)
        self.assertEqual(sj["results"], expected)
        self.assertEqual(len(sj["call_results"]), 3)
        for i, cr in enumerate(sj["call_results"]):
            self.assertEqual(cr["call_id"], sj["calls"][i]["call_id"])
            self.assertEqual(cr["status"], "matched")
            self.assertEqual(cr["result"], expected[i])
        self.assertEqual(sj["unassigned_results"], [])
        # result events carry the stable call_id association
        ev_path = self.state / "events" / f"{sid}.jsonl"
        ev_results = []
        for line in self.physical_records(ev_path):
            msg = self.strict_json(line)
            if msg.get("type") == "result":
                ev_results.append((msg.get("result"), msg.get("_claude_worker_call_id")))
        self.assertEqual([x[0] for x in ev_results], expected)
        self.assertEqual([x[1] for x in ev_results], [x["call_id"] for x in sj["calls"]])
        # text pairs each task with exactly its own result
        rt = self.run_cw(["show", sid, "--text"])
        self.assertEqual(rt.returncode, 0, rt.stderr)
        lines = rt.stdout.split("\n")
        pairs = []
        for i, line in enumerate(lines):
            if line.startswith("   task: "):
                self.assertTrue(lines[i + 1].startswith("   result: "),
                                lines[i:i + 2])
                pairs.append((line[len("   task: "):],
                              lines[i + 1][len("   result: "):]))
        self.assertEqual([x[0] for x in pairs], tasks)
        self.assertEqual([x[1] for x in pairs], expected)

    def test_show_missing_result_no_misalignment(self):
        d1 = self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:first"]))
        sid = d1["session_id"]
        r2 = self.run_cw(["resume", sid, "MODE_NO_RESULT"])
        self.assertEqual(r2.returncode, 1, r2.stdout + r2.stderr)
        d2 = self.parse(r2)
        self.assertFalse(d2["ok"])
        self.assertEqual(d2["error_code"], "RESULT_MISMATCH")
        d3 = self.parse(self.run_cw(["resume", sid, "ECHO:third"]))
        self.assertTrue(d3["ok"])
        self.assertEqual(d3["result"], "third")
        sj = self.strict_json(self.run_cw(["show", sid, "--json"]).stdout)
        self.assertEqual(len(sj["calls"]), 3)
        self.assertEqual(sj["results"], ["first", "third"])
        self.assertEqual([x["status"] for x in sj["call_results"]],
                         ["matched", "missing", "matched"])
        self.assertEqual([x["result"] for x in sj["call_results"]],
                         ["first", None, "third"])
        self.assertIn("结果缺失", sj["call_results"][1]["message"])
        self.assertEqual(sj["unassigned_results"], [])
        rt = self.run_cw(["show", sid, "--text"])
        lines = rt.stdout.split("\n")
        pairs = []
        for i, line in enumerate(lines):
            if line.startswith("   task: "):
                self.assertTrue(lines[i + 1].startswith("   result: "))
                pairs.append((line[len("   task: "):],
                              lines[i + 1][len("   result: "):]))
        self.assertEqual([x[0] for x in pairs], ["ECHO:first", "MODE_NO_RESULT", "ECHO:third"])
        self.assertEqual(pairs[0][1], "first")
        self.assertIn("结果缺失", pairs[1][1])
        self.assertNotIn("first", pairs[1][1])
        self.assertNotIn("third", pairs[1][1])
        self.assertEqual(pairs[2][1], "third")

    def test_show_corrupt_jsonl_no_misalignment(self):
        secret = "SECRET_CORRUPT_LINE_CONTENT_DO_NOT_ECHO"
        # corrupt calls.jsonl middle record
        st = self.home / "state_corrupt_calls"
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        d1 = self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:r1"], env_extra=env))
        sid = d1["session_id"]
        self.parse(self.run_cw(["resume", sid, "ECHO:r2"], env_extra=env))
        self.parse(self.run_cw(["resume", sid, "ECHO:r3"], env_extra=env))
        idx = st / "calls.jsonl"
        records = self.physical_records(idx)
        self.assertEqual(len(records), 3)
        records[1] = '{"broken": "' + secret
        idx.write_text("\n".join(records) + "\n", encoding="utf-8")
        r_list = self.run_cw(["list", "--json", "--limit", "10"], env_extra=env)
        self.assertEqual(r_list.returncode, 0, r_list.stderr)
        lj = self.strict_json(r_list.stdout)
        self.assertEqual(lj["count"], 2)
        self.assertEqual([x["task"] for x in lj["calls"]], ["ECHO:r1", "ECHO:r3"])
        self.assertIn("diagnostics", lj)
        diag_text = " ".join(d["message"] for d in lj["diagnostics"])
        self.assertIn(str(idx), diag_text)
        self.assertIn("line 2", diag_text)
        self.assertIn("JSONDecodeError", diag_text)
        self.assertIn(str(idx), r_list.stderr)
        self.assertIn("line 2", r_list.stderr)
        self.assertIn("JSONDecodeError", r_list.stderr)
        self.assertNotIn(secret, r_list.stdout)
        self.assertNotIn(secret, r_list.stderr)
        r_lt = self.run_cw(["list", "--limit", "10"], env_extra=env)
        self.assertEqual(len([x for x in r_lt.stdout.split("\n") if x.strip()]), 2)
        self.assertNotIn(secret, r_lt.stdout + r_lt.stderr)
        r_show = self.run_cw(["show", sid, "--json"], env_extra=env)
        self.assertEqual(r_show.returncode, 0, r_show.stderr)
        sj = self.strict_json(r_show.stdout)
        self.assertEqual(len(sj["calls"]), 2)
        self.assertEqual(sj["results"], ["r1", "r2", "r3"])
        self.assertEqual([x["status"] for x in sj["call_results"]], ["matched", "matched"])
        self.assertEqual([x["result"] for x in sj["call_results"]], ["r1", "r3"])
        self.assertEqual(len(sj["unassigned_results"]), 1)
        self.assertEqual(sj["unassigned_results"][0]["result"], "r2")
        self.assertTrue(sj["unassigned_results"][0]["call_id"])
        self.assertIn("line 2", " ".join(d["message"] for d in sj["diagnostics"]))
        self.assertNotIn(secret, r_show.stdout + r_show.stderr)
        r_st = self.run_cw(["show", sid, "--text"], env_extra=env)
        lines = r_st.stdout.split("\n")
        pairs = []
        for i, line in enumerate(lines):
            if line.startswith("   task: "):
                pairs.append((line[len("   task: "):],
                              lines[i + 1][len("   result: "):]))
        self.assertEqual(pairs, [("ECHO:r1", "r1"), ("ECHO:r3", "r3")])
        self.assertIn("无法确认归属", r_st.stdout)
        self.assertIn("r2", r_st.stdout)
        self.assertNotIn(secret, r_st.stdout + r_st.stderr)

        # corrupt events.jsonl result line: later results do not shift
        st2 = self.home / "state_corrupt_events"
        env2 = {"CLAUDE_WORKER_STATE_DIR": str(st2)}
        d1 = self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:r1"], env_extra=env2))
        sid2 = d1["session_id"]
        self.parse(self.run_cw(["resume", sid2, "ECHO:r2"], env_extra=env2))
        self.parse(self.run_cw(["resume", sid2, "ECHO:r3"], env_extra=env2))
        ev_path = st2 / "events" / f"{sid2}.jsonl"
        ev_lines = self.physical_records(ev_path)
        bad_lineno = None
        for i, line in enumerate(ev_lines):
            try:
                msg = self.strict_json(line)
            except Exception:
                continue
            if msg.get("type") == "result" and msg.get("result") == "r2":
                bad_lineno = i + 1
                ev_lines[i] = '{"type": "result", "result": "' + secret
                break
        self.assertIsNotNone(bad_lineno)
        ev_path.write_text("\n".join(ev_lines) + "\n", encoding="utf-8")
        r_show2 = self.run_cw(["show", sid2, "--json"], env_extra=env2)
        self.assertEqual(r_show2.returncode, 0, r_show2.stderr)
        sj2 = self.strict_json(r_show2.stdout)
        self.assertEqual(len(sj2["calls"]), 3)
        self.assertEqual(sj2["results"], ["r1", "r3"])
        self.assertEqual([x["status"] for x in sj2["call_results"]],
                         ["matched", "missing", "matched"])
        self.assertEqual([x["result"] for x in sj2["call_results"]], ["r1", None, "r3"])
        dtext = " ".join(d["message"] for d in sj2["diagnostics"])
        self.assertIn(str(ev_path), dtext)
        self.assertIn(f"line {bad_lineno}", dtext)
        self.assertIn("JSONDecodeError", dtext)
        self.assertIn(str(ev_path), r_show2.stderr)
        self.assertNotIn(secret, r_show2.stdout + r_show2.stderr)
        r_st2 = self.run_cw(["show", sid2, "--text"], env_extra=env2)
        lines2 = r_st2.stdout.split("\n")
        pairs2 = []
        for i, line in enumerate(lines2):
            if line.startswith("   task: "):
                pairs2.append((line[len("   task: "):],
                               lines2[i + 1][len("   result: "):]))
        self.assertEqual([x[0] for x in pairs2], ["ECHO:r1", "ECHO:r2", "ECHO:r3"])
        self.assertEqual(pairs2[0][1], "r1")
        self.assertIn("结果缺失", pairs2[1][1])
        self.assertEqual(pairs2[2][1], "r3")

        # truncated final calls line is diagnosed and skipped
        st3 = self.home / "state_truncated_tail"
        env3 = {"CLAUDE_WORKER_STATE_DIR": str(st3)}
        self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:t1"], env_extra=env3))
        self.parse(self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:t2"], env_extra=env3))
        idx3 = st3 / "calls.jsonl"
        recs3 = self.physical_records(idx3)
        self.assertEqual(len(recs3), 2)
        recs3[1] = recs3[1][:-8]
        idx3.write_text("\n".join(recs3), encoding="utf-8")  # no trailing newline
        r_tr = self.run_cw(["list", "--json"], env_extra=env3)
        self.assertEqual(r_tr.returncode, 0, r_tr.stderr)
        lj3 = self.strict_json(r_tr.stdout)
        self.assertEqual(lj3["count"], 1)
        self.assertEqual(lj3["calls"][0]["task"], "ECHO:t1")
        self.assertIn("incomplete final JSON record", r_tr.stderr)
        self.assertIn("line 2", r_tr.stderr)
        self.assertIn("JSONDecodeError", r_tr.stderr)

    def test_legacy_audit_compatibility(self):
        sid = "dddddddd-1111-2222-3333-444444444444"

        def make_legacy_state(name, results, include_init=True, calls=None,
                              meta=True):
            st = self.home / name
            (st / "events").mkdir(parents=True)
            if meta:
                (st / "sessions").mkdir()
                meta_obj = {
                    "session_id": sid,
                    "original_cwd": str(self.dirA),
                    "created": "2025-01-01T00:00:00",
                    "updated": "2025-01-01T00:00:10",
                    "model": "legacy-model",
                    "call_ids": [x.get("call_id") for x in (calls or []) if x.get("call_id")],
                }
                (st / "sessions" / f"{sid}.json").write_text(
                    json.dumps(meta_obj), encoding="utf-8")
            event_lines = []
            cwds = [str(self.dirA), str(self.dirB)]
            for i, result in enumerate(results):
                if include_init:
                    event_lines.append(json.dumps({
                        "type": "system", "subtype": "init",
                        "cwd": cwds[i % len(cwds)],
                        "session_id": sid, "tools": ["Glob", "Grep", "Read"]},
                        ensure_ascii=False))
                event_lines.append(json.dumps({
                    "type": "result", "subtype": "success", "is_error": False,
                    "result": result, "session_id": sid,
                    "usage": {"input_tokens": 1, "output_tokens": 2},
                    "total_cost_usd": 0.001, "num_turns": 1},
                    ensure_ascii=False))
            (st / "events" / f"{sid}.jsonl").write_text(
                "\n".join(event_lines) + "\n", encoding="utf-8")
            if calls is not None:
                (st / "calls.jsonl").write_text(
                    "\n".join(json.dumps(x, ensure_ascii=False) for x in calls) + "\n",
                    encoding="utf-8")
            return st, {"CLAUDE_WORKER_STATE_DIR": str(st)}

        def call_rec(cid, task, cwd, result, resume_of=None):
            rec = {
                "ts": "2025-01-01T00:00:01", "call_id": cid, "caller": "legacy",
                "cwd": cwd, "original_cwd": str(self.dirA),
                "task": task, "session_id": sid, "ok": True, "is_error": False,
                "error_code": None, "result_chars": len(result),
            }
            if resume_of:
                rec["resume_of"] = resume_of
            return rec

        # complete legacy events/calls with init boundaries remain readable
        calls_a = [call_rec("legacycid1", "old task one", str(self.dirA), "legacy one"),
                   call_rec("legacycid2", "old task two", str(self.dirB), "legacy two", sid)]
        st_a, env_a = make_legacy_state("legacy_a", ["legacy one", "legacy two"],
                                        include_init=True, calls=calls_a, meta=True)
        sj = self.strict_json(self.run_cw(["show", sid, "--json"], env_extra=env_a).stdout)
        self.assertEqual(len(sj["calls"]), 2)
        self.assertEqual(sj["results"], ["legacy one", "legacy two"])
        self.assertEqual([x["status"] for x in sj["call_results"]], ["matched", "matched"])
        self.assertEqual([x["result"] for x in sj["call_results"]],
                         ["legacy one", "legacy two"])
        self.assertEqual(sj["meta"]["original_cwd"], str(self.dirA))
        self.assertNotIn("add_dirs", sj["meta"])
        rt = self.run_cw(["show", sid, "--text"], env_extra=env_a)
        pairs = []
        lines = rt.stdout.split("\n")
        for i, line in enumerate(lines):
            if line.startswith("   task: "):
                pairs.append((line[len("   task: "):],
                              lines[i + 1][len("   result: "):]))
        self.assertEqual(pairs, [("old task one", "legacy one"),
                                 ("old task two", "legacy two")])
        # historical meta without add_dirs can still be resumed; mixed legacy/new aligns
        r_res = self.run_cw(["resume", sid, "ECHO:legacyresume"], env_extra=env_a)
        self.assertEqual(r_res.returncode, 0, r_res.stdout + r_res.stderr)
        d_res = self.strict_json(r_res.stdout)
        self.assertTrue(d_res["ok"])
        self.assertEqual(d_res["result"], "legacyresume")
        self.assertEqual(d_res["add_dirs"], [])
        sj2 = self.strict_json(self.run_cw(["show", sid, "--json"], env_extra=env_a).stdout)
        self.assertEqual(len(sj2["calls"]), 3)
        self.assertEqual(sj2["results"], ["legacy one", "legacy two", "legacyresume"])
        self.assertEqual([x["status"] for x in sj2["call_results"]],
                         ["matched", "matched", "matched"])
        self.assertEqual([x["result"] for x in sj2["call_results"]],
                         ["legacy one", "legacy two", "legacyresume"])

        # partial historical calls index: do not guess, report uncertainty
        for keep_idx in (0, 1):
            with self.subTest(partial_keep=keep_idx):
                calls_b = [calls_a[keep_idx]]
                st_b, env_b = make_legacy_state(f"legacy_partial_{keep_idx}",
                                                ["legacy one", "legacy two"],
                                                include_init=True, calls=calls_b, meta=False)
                r_b = self.run_cw(["show", sid, "--json"], env_extra=env_b)
                self.assertEqual(r_b.returncode, 0, r_b.stderr)
                sjb = self.strict_json(r_b.stdout)
                self.assertEqual(len(sjb["calls"]), 1)
                self.assertEqual(sjb["results"], ["legacy one", "legacy two"])
                self.assertEqual(sjb["call_results"][0]["status"], "uncertain")
                self.assertEqual(len(sjb["unassigned_results"]), 2)
                self.assertTrue(all("无法可靠关联" in x["reason"]
                                    for x in sjb["unassigned_results"]))
                r_tb = self.run_cw(["show", sid, "--text"], env_extra=env_b)
                self.assertIn("关联不确定", r_tb.stdout)
                self.assertIn("无法确认归属", r_tb.stdout)
                self.assertIn("legacy one", r_tb.stdout)
                self.assertIn("legacy two", r_tb.stdout)

        # historical result-only events with a single call: no call_id, no init
        # boundary, no meta.call_ids -> insufficient evidence, must stay uncertain
        # (v1.2.7 tightens the earlier single-pair fallback documented in README).
        calls_c = [call_rec("legacycidc", "solo task", str(self.dirA), "solo result")]
        st_c, env_c = make_legacy_state("legacy_single", ["solo result"],
                                        include_init=False, calls=calls_c, meta=False)
        sjc = self.strict_json(self.run_cw(["show", sid, "--json"], env_extra=env_c).stdout)
        self.assertEqual(sjc["results"], ["solo result"])
        self.assertEqual(sjc["call_results"][0]["status"], "uncertain")
        self.assertIsNone(sjc["call_results"][0]["result"])
        self.assertEqual(len(sjc["unassigned_results"]), 1)
        self.assertEqual(sjc["unassigned_results"][0]["result"], "solo result")

        # equal counts without call_id/init boundaries are not blindly index-paired
        calls_d = [call_rec("legacycidd1", "task one", str(self.dirA), "unmarked one"),
                   call_rec("legacycidd2", "task two", str(self.dirA), "unmarked two")]
        st_d, env_d = make_legacy_state("legacy_ambiguous", ["unmarked one", "unmarked two"],
                                        include_init=False, calls=calls_d, meta=False)
        sjd = self.strict_json(self.run_cw(["show", sid, "--json"], env_extra=env_d).stdout)
        self.assertEqual(len(sjd["calls"]), 2)
        self.assertEqual(sjd["results"], ["unmarked one", "unmarked two"])
        self.assertEqual([x["status"] for x in sjd["call_results"]],
                         ["uncertain", "uncertain"])
        self.assertEqual(len(sjd["unassigned_results"]), 2)
        r_td = self.run_cw(["show", sid, "--text"], env_extra=env_d)
        self.assertIn("关联不确定", r_td.stdout)
        self.assertIn("无法确认归属", r_td.stdout)


    def test_legacy_misalignment_requires_meta_integrity(self):
        sid = "12121212-1111-2222-3333-444444444444"

        def build(name, calls_spec, events_spec, meta_obj):
            st = self.home / name
            (st / "events").mkdir(parents=True)
            if meta_obj is not None:
                (st / "sessions").mkdir()
                (st / "sessions" / f"{sid}.json").write_text(
                    json.dumps(meta_obj), encoding="utf-8")
            with open(st / "calls.jsonl", "w", encoding="utf-8") as fh:
                for x in calls_spec:
                    rec = {
                        "call_id": f"cid{x}", "caller": "legacy", "cwd": str(self.dirA),
                        "task": f"task {x}", "session_id": sid, "ok": True,
                        "is_error": False, "result_chars": 4,
                    }
                    fh.write(json.dumps(rec) + "\n")
            lines = []
            for x in events_spec:
                lines.append(json.dumps({
                    "type": "system", "subtype": "init", "cwd": str(self.dirA),
                    "session_id": sid, "tools": []}))
                lines.append(json.dumps({
                    "type": "result", "is_error": False,
                    "result": f"res{x}", "session_id": sid}))
            (st / "events" / f"{sid}.jsonl").write_text(
                "\n".join(lines) + "\n", encoding="utf-8")
            return st, {"CLAUDE_WORKER_STATE_DIR": str(st)}

        # calls and events each lost a different call; equal lengths/cwd/count
        st, env = build("legacy_mismatch_2x2", ["A", "B"], ["B", "C"],
                        {"session_id": sid, "original_cwd": str(self.dirA),
                         "call_ids": ["cidA", "cidB", "cidC"]})
        r = self.run_cw(["show", sid, "--json"], env_extra=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        sj = self.strict_json(r.stdout)
        self.assertEqual([x["status"] for x in sj["call_results"]],
                         ["uncertain", "uncertain"])
        self.assertEqual([x["result"] for x in sj["call_results"]], [None, None])
        self.assertEqual(sj["results"], ["resB", "resC"])
        self.assertEqual([x["result"] for x in sj["unassigned_results"]],
                         ["resB", "resC"])
        self.assertTrue(all("call_ids" in x["reason"] or "不一致" in x["reason"]
                            for x in sj["unassigned_results"]))
        rt = self.run_cw(["show", sid, "--text"], env_extra=env)
        self.assertIn("关联不确定", rt.stdout)
        self.assertIn("无法确认归属", rt.stdout)
        lines = rt.stdout.split("\n")
        for i, line in enumerate(lines):
            if line.startswith("   task: "):
                self.assertIn("关联不确定", lines[i + 1])

        st, env = build("legacy_mismatch_1x1", ["A"], ["B"],
                        {"session_id": sid, "original_cwd": str(self.dirA),
                         "call_ids": ["cidA", "cidB"]})
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual(sj["call_results"][0]["status"], "uncertain")
        self.assertEqual(sj["results"], ["resB"])
        self.assertEqual(len(sj["unassigned_results"]), 1)

        # meta exists but has no call_ids: index integrity cannot be confirmed
        st, env = build("legacy_no_meta_ids", ["A", "B"], ["A", "B"],
                        {"session_id": sid, "original_cwd": str(self.dirA)})
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual([x["status"] for x in sj["call_results"]],
                         ["uncertain", "uncertain"])
        self.assertEqual(len(sj["unassigned_results"]), 2)

        # equal-length, same-cwd historical segments have multiple valid
        # mappings; tightened semantic: cannot uniquely assign -> uncertain
        # with both results retained in unassigned_results.
        st, env = build("legacy_meta_ok", ["A", "B"], ["A", "B"],
                        {"session_id": sid, "original_cwd": str(self.dirA),
                         "call_ids": ["cidA", "cidB"]})
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual([x["status"] for x in sj["call_results"]],
                         ["uncertain", "uncertain"])
        self.assertEqual([x["result"] for x in sj["call_results"]],
                         [None, None])
        self.assertEqual(sorted(u["result"] for u in sj["unassigned_results"]),
                         ["resA", "resB"])
        # positive control with distinct cwd evidence yields a unique mapping
        st, env = build("legacy_meta_unique", ["A", "B"], ["A", "B"],
                        {"session_id": sid, "original_cwd": str(self.dirA),
                         "call_ids": ["cidA", "cidB"]})
        calls_path = st / "calls.jsonl"
        calls_mut = []
        for line in calls_path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            r["cwd"] = str(self.dirA) if r["call_id"] == "cidA" else str(self.dirB)
            calls_mut.append(json.dumps(r))
        calls_path.write_text("\n".join(calls_mut) + "\n", encoding="utf-8")
        ev_path = st / "events" / f"{sid}.jsonl"
        ev_mut = []
        idx = 0
        for line in ev_path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r.get("subtype") == "init":
                r["cwd"] = str(self.dirA) if idx == 0 else str(self.dirB)
                idx += 1
            ev_mut.append(json.dumps(r))
        ev_path.write_text("\n".join(ev_mut) + "\n", encoding="utf-8")
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual([x["status"] for x in sj["call_results"]],
                         ["matched", "matched"])
        self.assertEqual([x["result"] for x in sj["call_results"]],
                         ["resA", "resB"])

    def test_append_handles_missing_newline_and_truncated_tail(self):
        sid_old = "23232323-1111-2222-3333-444444444444"
        old_call = {
            "call_id": "oldcid", "caller": "old", "cwd": str(self.dirA),
            "task": "ECHO:old", "session_id": sid_old, "ok": True,
            "is_error": False, "result_chars": 3,
        }
        old_s = json.dumps(old_call, ensure_ascii=False)

        # complete final record without trailing newline: don't lose old record
        st = self.home / "append_calls_valid"
        st.mkdir()
        (st / "calls.jsonl").write_text(old_s, encoding="utf-8")
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:new"],
                        env_extra=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        d = self.strict_json(r.stdout)
        self.assertTrue(d["ok"])
        self.assertFalse(d["audit_ok"])
        self.assertIn("trailing newline", d["audit_error"] or "")
        self.assertIn(str(st / "calls.jsonl"), r.stderr)
        raw = (st / "calls.jsonl").read_text(encoding="utf-8")
        self.assertTrue(raw.startswith(old_s + "\n"))
        recs = [self.strict_json(x) for x in raw.split("\n") if x]
        self.assertEqual([x["task"] for x in recs], ["ECHO:old", "ECHO:new"])
        self.assertFalse(recs[-1].get("audit_ok", True))
        self.assertTrue(any("trailing newline" in w
                            for w in recs[-1].get("audit_warnings", [])))

        # truncated final fragment: preserve it, separate line, append safely
        st = self.home / "append_calls_truncated"
        st.mkdir()
        frag = '{"call_id":"broken","task":"SECRET_TRUNCATED_CALL_FRAG'
        (st / "calls.jsonl").write_text(old_s + "\n" + frag, encoding="utf-8")
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:new2"],
                        env_extra=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        d = self.strict_json(r.stdout)
        self.assertTrue(d["ok"])
        self.assertFalse(d["audit_ok"])
        self.assertIn("truncated", d["audit_error"] or "")
        self.assertIn("trailing newline", d["audit_error"] or "")
        raw = (st / "calls.jsonl").read_text(encoding="utf-8")
        self.assertTrue(raw.startswith(old_s + "\n" + frag + "\n"))
        lines = [x for x in raw.split("\n") if x]
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[1], frag)
        self.assertEqual(self.strict_json(lines[0])["task"], "ECHO:old")
        self.assertEqual(self.strict_json(lines[2])["task"], "ECHO:new2")
        rl = self.run_cw(["list", "--json"], env_extra=env)
        self.assertEqual(rl.returncode, 0)
        lj = self.strict_json(rl.stdout)
        self.assertEqual(lj["count"], 2)
        self.assertEqual([x["task"] for x in lj["calls"]], ["ECHO:old", "ECHO:new2"])
        self.assertIn("line 2", " ".join(x["message"] for x in lj["diagnostics"]))
        self.assertNotIn("SECRET_TRUNCATED_CALL_FRAG", rl.stdout + rl.stderr)

        # events complete final line without newline: preserve old result
        st = self.home / "append_events_valid"
        (st / "events").mkdir(parents=True)
        (st / "sessions").mkdir()
        sid = "34343434-1111-2222-3333-444444444444"
        old_ev_raw = (json.dumps({"type": "system", "subtype": "init",
                                  "cwd": str(self.dirA), "session_id": sid,
                                  "tools": []}) + "\n" +
                      json.dumps({"type": "result", "is_error": False,
                                  "result": "oldres", "session_id": sid}))
        (st / "events" / f"{sid}.jsonl").write_text(old_ev_raw, encoding="utf-8")
        (st / "sessions" / f"{sid}.json").write_text(
            json.dumps({"session_id": sid, "original_cwd": str(self.dirA),
                        "created": "x", "updated": "y", "call_ids": ["oldcid"],
                        "add_dirs": []}), encoding="utf-8")
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        r = self.run_cw(["resume", sid, "ECHO:newres"], env_extra=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        d = self.strict_json(r.stdout)
        self.assertTrue(d["ok"])
        self.assertFalse(d["audit_ok"])
        self.assertIn(str(st / "events" / f"{sid}.jsonl"), r.stderr)
        self.assertIn("trailing newline", r.stderr)
        ev_raw = (st / "events" / f"{sid}.jsonl").read_text(encoding="utf-8")
        self.assertTrue(ev_raw.startswith(old_ev_raw + "\n"))
        for line in ev_raw.split("\n"):
            if line:
                self.strict_json(line)
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual(sj["results"], ["oldres", "newres"])

        # events truncated fragment no newline: diagnose, new events separate
        st = self.home / "append_events_truncated"
        (st / "events").mkdir(parents=True)
        (st / "sessions").mkdir()
        sid = "35353535-1111-2222-3333-444444444444"
        init_line = json.dumps({"type": "system", "subtype": "init",
                                "cwd": str(self.dirA), "session_id": sid,
                                "tools": []})
        frag = '{"type": "result", "result": "SECRET_EV_TRUNC'
        (st / "events" / f"{sid}.jsonl").write_text(init_line + "\n" + frag,
                                                    encoding="utf-8")
        (st / "sessions" / f"{sid}.json").write_text(
            json.dumps({"session_id": sid, "original_cwd": str(self.dirA),
                        "created": "x", "updated": "y", "call_ids": ["oldcid"],
                        "add_dirs": []}), encoding="utf-8")
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        r = self.run_cw(["resume", sid, "ECHO:new4"], env_extra=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        d = self.strict_json(r.stdout)
        self.assertTrue(d["ok"])
        self.assertFalse(d["audit_ok"])
        self.assertIn("truncated", d["audit_error"] or "")
        self.assertIn("trailing newline", d["audit_error"] or "")
        ev_path = st / "events" / f"{sid}.jsonl"
        ev_raw = ev_path.read_text(encoding="utf-8")
        self.assertTrue(ev_raw.startswith(init_line + "\n" + frag + "\n"))
        rs = self.run_cw(["show", sid, "--json"], env_extra=env)
        self.assertEqual(rs.returncode, 0)
        sj = self.strict_json(rs.stdout)
        self.assertEqual(sj["results"], ["new4"])
        self.assertIn("line 2", " ".join(x["message"] for x in sj.get("diagnostics", [])))
        self.assertNotIn("SECRET_EV_TRUNC", rs.stdout + rs.stderr)

        # combined calls + events both lacking trailing newlines on one resume
        st = self.home / "append_both_valid"
        (st / "events").mkdir(parents=True)
        (st / "sessions").mkdir()
        sid = "36363636-1111-2222-3333-444444444444"
        old_call = {
            "call_id": "oldcid", "caller": "old", "cwd": str(self.dirA),
            "task": "ECHO:oldres", "session_id": sid, "ok": True,
            "is_error": False, "result_chars": 6,
        }
        old_s = json.dumps(old_call)
        (st / "calls.jsonl").write_text(old_s, encoding="utf-8")
        old_ev_raw = (json.dumps({"type": "system", "subtype": "init",
                                  "cwd": str(self.dirA), "session_id": sid,
                                  "tools": []}) + "\n" +
                      json.dumps({"type": "result", "is_error": False,
                                  "result": "oldres", "session_id": sid}))
        (st / "events" / f"{sid}.jsonl").write_text(old_ev_raw, encoding="utf-8")
        (st / "sessions" / f"{sid}.json").write_text(
            json.dumps({"session_id": sid, "original_cwd": str(self.dirA),
                        "created": "x", "updated": "y", "call_ids": ["oldcid"],
                        "add_dirs": []}), encoding="utf-8")
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        r = self.run_cw(["resume", sid, "ECHO:newboth"], env_extra=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        d = self.strict_json(r.stdout)
        self.assertTrue(d["ok"])
        self.assertFalse(d["audit_ok"])
        self.assertIn("calls.jsonl", d["audit_error"] or "")
        self.assertIn("events", d["audit_error"] or "")
        self.assertIn("trailing newline", r.stderr)
        raw_calls = (st / "calls.jsonl").read_text(encoding="utf-8")
        self.assertTrue(raw_calls.startswith(old_s + "\n"))
        self.assertEqual(len([x for x in raw_calls.split("\n") if x]), 2)
        self.assertTrue((st / "events" / f"{sid}.jsonl").read_text(
            encoding="utf-8").startswith(old_ev_raw + "\n"))
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual(sj["results"], ["oldres", "newboth"])

    def test_invalid_unicode_audit_records_are_isolated(self):
        sid = "44444444-1111-2222-3333-444444444444"
        st = self.home / "bad_unicode_calls"
        st.mkdir()
        good1 = {"call_id": "g1", "caller": "ok", "cwd": str(self.dirA),
                 "task": "good1", "session_id": sid, "ok": True,
                 "is_error": False, "result_chars": 1}
        good2 = {"call_id": "g2", "caller": "ok", "cwd": str(self.dirA),
                 "task": "good2", "session_id": sid, "ok": True,
                 "is_error": False, "result_chars": 1}
        good3 = {"call_id": "g3", "caller": "ok", "cwd": str(self.dirA),
                 "task": "good3\u2028😀", "session_id": sid, "ok": True,
                 "is_error": False, "result_chars": 1}
        bad_utf8 = (b'{"call_id":"b1","caller":"bad","task":"SECRET_UTF8_\xff\xfe",'
                    b'"session_id":"' + sid.encode() + b'","ok":true}')
        sur_hi = ('{"call_id":"b2","caller":"bad","task":"SECRET_SUR_HI\\ud800",'
                  f'"session_id":"{sid}","ok":true}}').encode("utf-8")
        sur_lo = ('{"call_id":"b3","caller":"bad","task":"SECRET_SUR_LO\\udc80",'
                  f'"session_id":"{sid}","ok":true}}').encode("utf-8")
        lines = [json.dumps(good1, ensure_ascii=False).encode("utf-8"),
                 bad_utf8,
                 json.dumps(good2, ensure_ascii=False).encode("utf-8"),
                 sur_hi, sur_lo,
                 json.dumps(good3, ensure_ascii=False).encode("utf-8")]
        (st / "calls.jsonl").write_bytes(b"\n".join(lines) + b"\n")
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        r = self.run_cw(["list", "--json"], env_extra=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        r.stdout.encode("utf-8").decode("utf-8")
        lj = self.strict_json(r.stdout)
        self.assertEqual(lj["count"], 3)
        self.assertEqual([x["task"] for x in lj["calls"]],
                         ["good1", "good2", "good3\u2028😀"])
        dm = {x["line"]: x for x in lj["diagnostics"]}
        self.assertEqual(set(dm), {2, 4, 5})
        self.assertEqual(dm[2]["kind"], "invalid_utf8")
        self.assertEqual(dm[2]["error"], "UnicodeDecodeError")
        self.assertEqual(dm[4]["kind"], "invalid_unicode")
        self.assertEqual(dm[4]["error"], "UnicodeError")
        self.assertIn("U+D800", dm[4]["message"])
        self.assertIn("U+DC80", dm[5]["message"])
        for secret in ("SECRET_UTF8", "SECRET_SUR_HI", "SECRET_SUR_LO"):
            self.assertNotIn(secret, r.stdout + r.stderr)

        # events with invalid UTF-8 / surrogate lines: valid result survives
        st2 = self.home / "bad_unicode_events"
        (st2 / "events").mkdir(parents=True)
        call = {"call_id": "cg", "caller": "ok", "cwd": str(self.dirA),
                "task": "task good", "session_id": sid, "ok": True,
                "is_error": False, "result_chars": 7}
        (st2 / "calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
        ev_lines = [
            json.dumps({"type": "system", "subtype": "init", "cwd": str(self.dirA),
                        "session_id": sid, "tools": []}).encode("utf-8"),
            (b'{"type":"result","is_error":false,"result":"SECRET_EV_UTF8_\xff",'
             b'"session_id":"' + sid.encode() + b'"}'),
            ('{"type":"result","is_error":false,"result":"SECRET_EV_SUR\\ud800",'
             f'"session_id":"{sid}"}}').encode("utf-8"),
            json.dumps({"type": "result", "is_error": False, "result": "goodres",
                        "session_id": sid, "_claude_worker_call_id": "cg"}).encode(),
        ]
        (st2 / "events" / f"{sid}.jsonl").write_bytes(b"\n".join(ev_lines) + b"\n")
        env2 = {"CLAUDE_WORKER_STATE_DIR": str(st2)}
        rs = self.run_cw(["show", sid, "--json"], env_extra=env2)
        self.assertEqual(rs.returncode, 0, rs.stderr)
        rs.stdout.encode("utf-8").decode("utf-8")
        sj = self.strict_json(rs.stdout)
        self.assertEqual(sj["results"], ["goodres"])
        self.assertEqual(sj["call_results"][0]["status"], "matched")
        dmap = {x["line"]: x["kind"] for x in sj["diagnostics"]}
        self.assertEqual(dmap[2], "invalid_utf8")
        self.assertEqual(dmap[3], "invalid_unicode")
        for secret in ("SECRET_EV_UTF8", "SECRET_EV_SUR"):
            self.assertNotIn(secret, rs.stdout + rs.stderr)

        # live model output with lone surrogate: sanitized, valid UTF-8 JSON
        rlive = self.run_cw(["run", "--cwd", str(self.dirA), "MODE_SURROGATE"])
        self.assertEqual(rlive.returncode, 0, rlive.stderr)
        rlive.stdout.encode("utf-8").decode("utf-8")
        dl = self.strict_json(rlive.stdout)
        self.assertTrue(dl["ok"])
        self.assertFalse(dl["audit_ok"])
        self.assertIn("surrogate", dl["audit_error"] or "")
        self.assertIn("\ufffd", dl["result"])
        self.assertEqual(_first_lone_surrogate(dl), None)
        self.assertNotIn("\ud800", dl["result"])
        for path_s in (self.state / "calls.jsonl", Path(dl["events"])):
            raw = Path(path_s).read_bytes()
            raw.decode("utf-8")
            for line in raw.decode("utf-8").split("\n"):
                if line:
                    self.assertIsNone(_first_lone_surrogate(self.strict_json(line)))
        sl = self.run_cw(["show", dl["session_id"], "--json"])
        self.assertEqual(sl.returncode, 0, sl.stderr)
        sl.stdout.encode("utf-8").decode("utf-8")
        self.assertEqual(self.strict_json(sl.stdout)["results"], [dl["result"]])

    def test_result_missing_and_null_attributes(self):
        sid = "45454545-1111-2222-3333-444444444444"
        st = self.home / "result_attrs"
        (st / "events").mkdir(parents=True)
        calls = [
            {"call_id": "m1", "caller": "c", "cwd": str(self.dirA),
             "task": "task missing", "session_id": sid, "ok": True,
             "is_error": False, "result_chars": 4},
            {"call_id": "m2", "caller": "c", "cwd": str(self.dirA),
             "task": "task null", "session_id": sid, "ok": True,
             "is_error": False, "result_chars": 4},
            {"call_id": "m3", "caller": "c", "cwd": str(self.dirA),
             "task": "task normal", "session_id": sid, "ok": True,
             "is_error": False, "result_chars": 2},
            {"call_id": "m4", "caller": "c", "cwd": str(self.dirA),
             "task": "task error", "session_id": sid, "ok": False,
             "is_error": True, "result_chars": 4},
            {"call_id": "m5", "caller": "c", "cwd": str(self.dirA),
             "task": "task error-no-text", "session_id": sid, "ok": False,
             "is_error": True, "result_chars": 0},
            {"call_id": "m6", "caller": "c", "cwd": str(self.dirA),
             "task": "task error-null", "session_id": sid, "ok": False,
             "is_error": True, "result_chars": 0},
        ]
        (st / "calls.jsonl").write_text(
            "\n".join(json.dumps(x) for x in calls) + "\n", encoding="utf-8")
        events = [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": []},
            {"type": "result", "is_error": False, "session_id": sid,
             "_claude_worker_call_id": "m1"},
            {"type": "result", "is_error": False, "result": None,
             "session_id": sid, "_claude_worker_call_id": "m2"},
            {"type": "result", "is_error": False, "result": "ok",
             "session_id": sid, "_claude_worker_call_id": "m3"},
            {"type": "result", "is_error": True, "result": "boom",
             "session_id": sid, "_claude_worker_call_id": "m4"},
            {"type": "result", "is_error": True, "session_id": sid,
             "_claude_worker_call_id": "m5"},
            {"type": "result", "is_error": True, "result": None,
             "session_id": sid, "_claude_worker_call_id": "m6"},
        ]
        ev_path = st / "events" / f"{sid}.jsonl"
        ev_path.write_text("\n".join(json.dumps(x) for x in events) + "\n",
                           encoding="utf-8")
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        r = self.run_cw(["show", sid, "--json"], env_extra=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        sj = self.strict_json(r.stdout)
        self.assertEqual(sj["results"], ["ok", "boom", "", ""])
        self.assertNotIn("null", sj["results"])
        statuses = [x["status"] for x in sj["call_results"]]
        self.assertEqual(statuses, ["uncertain", "uncertain", "matched",
                                    "matched", "matched", "matched"])
        self.assertIsNone(sj["call_results"][0]["result"])
        self.assertIsNone(sj["call_results"][1]["result"])
        self.assertIn("属性缺失", sj["call_results"][0]["message"])
        self.assertIn("null", sj["call_results"][1]["message"])
        self.assertEqual(sj["call_results"][2]["result"], "ok")
        self.assertEqual(sj["call_results"][3]["result"], "boom")
        self.assertTrue(sj["call_results"][3]["is_error"])
        self.assertEqual(sj["call_results"][4]["result"], "")
        self.assertEqual(sj["call_results"][4]["result_kind"], "error_missing")
        self.assertEqual(sj["call_results"][5]["result"], "")
        self.assertEqual(sj["call_results"][5]["result_kind"], "error_null")
        self.assertEqual([x["result_kind"] for x in sj["invalid_results"]],
                         ["missing", "null"])
        diag_lines = sorted(x["line"] for x in sj["diagnostics"]
                            if x["kind"] == "invalid_result_event")
        self.assertEqual(diag_lines, [2, 3])
        rt = self.run_cw(["show", sid, "--text"], env_extra=env)
        self.assertNotIn("result: null", rt.stdout)
        lines = rt.stdout.split("\n")
        pairs = []
        for i, line in enumerate(lines):
            if line.startswith("   task: "):
                pairs.append((line[len("   task: "):],
                              lines[i + 1][len("   result: "):]))
        self.assertEqual([x[0] for x in pairs],
                         ["task missing", "task null", "task normal",
                          "task error", "task error-no-text", "task error-null"])
        self.assertIn("结果无效", pairs[0][1])
        self.assertIn("属性缺失", pairs[0][1])
        self.assertIn("结果无效", pairs[1][1])
        self.assertIn("null", pairs[1][1])
        self.assertEqual(pairs[2][1], "ok")
        self.assertEqual(pairs[3][1], "boom")
        self.assertIn("错误事件", pairs[4][1])
        self.assertIn("错误事件", pairs[5][1])
        self.assertIn("无效 result 事件", rt.stdout)

    def test_association_order_duplicates_and_mixed_errors(self):
        sid = "68686868-1111-2222-3333-444444444444"
        st = self.home / "assoc_order"
        (st / "events").mkdir(parents=True)
        calls = [{"call_id": f"c{i}", "caller": "x", "cwd": str(self.dirA),
                  "task": f"T{i}", "session_id": sid, "ok": True,
                  "is_error": False, "result_chars": 2} for i in (1, 2, 3)]
        (st / "calls.jsonl").write_text(
            "\n".join(json.dumps(x) for x in calls) + "\n", encoding="utf-8")
        events = [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": []},
            {"type": "result", "is_error": False, "result": "r2",
             "session_id": sid, "_claude_worker_call_id": "c2"},
            {"type": "result", "is_error": False, "result": "r1",
             "session_id": sid, "_claude_worker_call_id": "c1"},
            {"type": "result", "is_error": False, "result": "r3a",
             "session_id": sid, "_claude_worker_call_id": "c3"},
            {"type": "result", "is_error": False, "result": "r3b",
             "session_id": sid, "_claude_worker_call_id": "c3"},
        ]
        (st / "events" / f"{sid}.jsonl").write_text(
            "\n".join(json.dumps(x) for x in events) + "\n", encoding="utf-8")
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual([x["result"] for x in sj["call_results"][:2]],
                         ["r1", "r2"])
        self.assertEqual(sj["call_results"][2]["status"], "uncertain")
        self.assertEqual([x["result"] for x in sj["unassigned_results"]],
                         ["r3a", "r3b"])
        self.assertEqual(sj["results"], ["r2", "r1", "r3a", "r3b"])

        sid2 = "79797979-1111-2222-3333-444444444444"
        st2 = self.home / "assoc_dup_calls"
        (st2 / "events").mkdir(parents=True)
        dup = [
            {"call_id": "dup", "caller": "x", "cwd": str(self.dirA),
             "task": "D1", "session_id": sid2, "ok": True, "is_error": False},
            {"call_id": "dup", "caller": "x", "cwd": str(self.dirA),
             "task": "D2", "session_id": sid2, "ok": True, "is_error": False},
        ]
        (st2 / "calls.jsonl").write_text(
            "\n".join(json.dumps(x) for x in dup) + "\n", encoding="utf-8")
        (st2 / "events" / f"{sid2}.jsonl").write_text(
            json.dumps({"type": "result", "is_error": False, "result": "rd",
                        "session_id": sid2,
                        "_claude_worker_call_id": "dup"}) + "\n",
            encoding="utf-8")
        env2 = {"CLAUDE_WORKER_STATE_DIR": str(st2)}
        sj2 = self.strict_json(self.run_cw(["show", sid2, "--json"],
                                           env_extra=env2).stdout)
        self.assertEqual([x["status"] for x in sj2["call_results"]],
                         ["uncertain", "uncertain"])
        self.assertEqual(len(sj2["unassigned_results"]), 1)

    def test_session_id_contradiction_not_matched(self):
        sid = "66666666-1111-2222-3333-444444444444"
        other = "77777777-1111-2222-3333-444444444444"
        st = self.home / "sid_contradiction"
        (st / "events").mkdir(parents=True)
        call = {"call_id": "cid7", "caller": "c", "cwd": str(self.dirA),
                "task": "task7", "session_id": sid, "ok": True,
                "is_error": False, "result_chars": 6}
        (st / "calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
        events = [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": []},
            {"type": "result", "is_error": False, "result": "ans7ok",
             "session_id": other, "_claude_worker_call_id": "cid7"},
        ]
        (st / "events" / f"{sid}.jsonl").write_text(
            "\n".join(json.dumps(x) for x in events) + "\n", encoding="utf-8")
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        r = self.run_cw(["show", sid, "--json"], env_extra=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        sj = self.strict_json(r.stdout)
        self.assertEqual(sj["results"], ["ans7ok"])
        self.assertEqual(sj["call_results"][0]["status"], "uncertain")
        self.assertIsNone(sj["call_results"][0]["result"])
        self.assertIn("session_id", sj["call_results"][0]["message"])
        self.assertEqual(len(sj["unassigned_results"]), 1)
        self.assertIn("session_id", sj["unassigned_results"][0]["reason"])
        self.assertTrue(any(x["kind"] == "session_mismatch"
                            for x in sj.get("diagnostics", [])))
        rt = self.run_cw(["show", sid, "--text"], env_extra=env)
        lines = rt.stdout.split("\n")
        for i, line in enumerate(lines):
            if line.startswith("   task: "):
                self.assertIn("关联不确定", lines[i + 1])
        self.assertIn("无法确认归属", rt.stdout)

        # legacy init with contradictory session_id must not match either
        sid2 = "67676767-1111-2222-3333-444444444444"
        st2 = self.home / "sid_contradiction_legacy"
        (st2 / "events").mkdir(parents=True)
        (st2 / "sessions").mkdir()
        call2 = dict(call, call_id="leg8", session_id=sid2, result_chars=6)
        (st2 / "calls.jsonl").write_text(json.dumps(call2) + "\n", encoding="utf-8")
        (st2 / "sessions" / f"{sid2}.json").write_text(json.dumps({
            "session_id": sid2, "original_cwd": str(self.dirA),
            "call_ids": ["leg8"]}), encoding="utf-8")
        ev2 = [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": other, "tools": []},
            {"type": "result", "is_error": False, "result": "ans8ok",
             "session_id": sid2},
        ]
        (st2 / "events" / f"{sid2}.jsonl").write_text(
            "\n".join(json.dumps(x) for x in ev2) + "\n", encoding="utf-8")
        env2 = {"CLAUDE_WORKER_STATE_DIR": str(st2)}
        sj2 = self.strict_json(self.run_cw(["show", sid2, "--json"],
                                           env_extra=env2).stdout)
        self.assertEqual(sj2["call_results"][0]["status"], "uncertain")
        self.assertEqual(len(sj2["unassigned_results"]), 1)
        self.assertIn("session_id", sj2["unassigned_results"][0]["reason"])


    def test_mixed_init_call_id_and_scrambled_segments(self):
        sid = "91919191-1111-2222-3333-444444444444"
        calls = [
            {"call_id": "c1", "caller": "x", "cwd": str(self.dirA),
             "task": "T1", "session_id": sid, "ok": True,
             "is_error": False, "result_chars": 2},
            {"call_id": "c2", "caller": "x", "cwd": str(self.dirA),
             "task": "T2", "session_id": sid, "ok": True,
             "is_error": False, "result_chars": 2},
        ]
        st = self.home / "mixed_scrambled"
        (st / "events").mkdir(parents=True)
        (st / "sessions").mkdir()
        (st / "calls.jsonl").write_text(
            "\n".join(json.dumps(x) for x in calls) + "\n", encoding="utf-8")
        events = [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": [], "_claude_worker_call_id": "c2"},
            {"type": "result", "is_error": False, "result": "r2",
             "session_id": sid},
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": [], "_claude_worker_call_id": "c1"},
            {"type": "result", "is_error": False, "result": "r1",
             "session_id": sid},
        ]
        (st / "events" / f"{sid}.jsonl").write_text(
            "\n".join(json.dumps(x) for x in events) + "\n", encoding="utf-8")
        (st / "sessions" / f"{sid}.json").write_text(json.dumps({
            "session_id": sid, "original_cwd": str(self.dirA),
            "call_ids": ["c1", "c2"]}), encoding="utf-8")
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual([(x["call_id"], x["status"], x["result"])
                          for x in sj["call_results"]],
                         [("c1", "matched", "r1"), ("c2", "matched", "r2")])
        self.assertEqual(sj["unassigned_results"], [])
        self.assertFalse(sj.get("diagnostics"))
        rt = self.run_cw(["show", sid, "--text"], env_extra=env)
        pairs = []
        lines = rt.stdout.split("\n")
        for i, line in enumerate(lines):
            if line.startswith("   task: "):
                pairs.append((line[len("   task: "):],
                              lines[i + 1][len("   result: "):]))
        self.assertEqual(pairs, [("T1", "r1"), ("T2", "r2")])

        # result call_id contradicts the containing init segment call_id
        st2 = self.home / "mixed_callid_conflict"
        (st2 / "events").mkdir(parents=True)
        (st2 / "calls.jsonl").write_text(
            "\n".join(json.dumps(x) for x in calls) + "\n", encoding="utf-8")
        events2 = [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": [], "_claude_worker_call_id": "c2"},
            {"type": "result", "is_error": False, "result": "rx",
             "session_id": sid, "_claude_worker_call_id": "c1"},
        ]
        (st2 / "events" / f"{sid}.jsonl").write_text(
            "\n".join(json.dumps(x) for x in events2) + "\n", encoding="utf-8")
        env2 = {"CLAUDE_WORKER_STATE_DIR": str(st2)}
        sj2 = self.strict_json(self.run_cw(["show", sid, "--json"],
                                           env_extra=env2).stdout)
        self.assertEqual([x["status"] for x in sj2["call_results"]],
                         ["uncertain", "uncertain"])
        self.assertEqual([x["result"] for x in sj2["call_results"]], [None, None])
        self.assertEqual([x["result"] for x in sj2["unassigned_results"]], ["rx"])
        self.assertEqual(sj2["results"], ["rx"])
        cm = [x for x in sj2["diagnostics"] if x["kind"] == "call_id_mismatch"]
        self.assertEqual(sorted(x["line"] for x in cm), [1, 2])

        # mixed init call_id position contradicts calls index: positional legacy
        # segment must not be matched by array position
        st3 = self.home / "mixed_pos_conflict"
        (st3 / "events").mkdir(parents=True)
        (st3 / "sessions").mkdir()
        (st3 / "calls.jsonl").write_text(
            "\n".join(json.dumps(x) for x in calls) + "\n", encoding="utf-8")
        events3 = [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": [], "_claude_worker_call_id": "c2"},
            {"type": "result", "is_error": False, "result": "r2",
             "session_id": sid},
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": []},
            {"type": "result", "is_error": False, "result": "r1",
             "session_id": sid},
        ]
        (st3 / "events" / f"{sid}.jsonl").write_text(
            "\n".join(json.dumps(x) for x in events3) + "\n", encoding="utf-8")
        (st3 / "sessions" / f"{sid}.json").write_text(json.dumps({
            "session_id": sid, "original_cwd": str(self.dirA),
            "call_ids": ["c1", "c2"]}), encoding="utf-8")
        env3 = {"CLAUDE_WORKER_STATE_DIR": str(st3)}
        sj3 = self.strict_json(self.run_cw(["show", sid, "--json"],
                                           env_extra=env3).stdout)
        self.assertEqual(sj3["call_results"][0]["status"], "uncertain")
        self.assertEqual(sj3["call_results"][1]["status"], "matched")
        self.assertEqual(sj3["call_results"][1]["result"], "r2")
        self.assertEqual([x["result"] for x in sj3["unassigned_results"]], ["r1"])

    def test_identity_consistency_physical_diagnostics(self):
        sid = "92929292-1111-2222-3333-444444444444"
        other = "93939393-1111-2222-3333-444444444444"

        def base(st, call, events):
            (st / "events").mkdir(parents=True)
            if call is not None:
                (st / "calls.jsonl").write_text(json.dumps(call) + "\n",
                                                encoding="utf-8")
            (st / "events" / f"{sid}.jsonl").write_text(
                "\n".join(json.dumps(x) for x in events) + "\n", encoding="utf-8")

        call = {"call_id": "c1", "caller": "x", "cwd": str(self.dirA),
                "task": "T1", "session_id": sid, "ok": True,
                "is_error": False, "result_chars": 2}

        # contradictory init (line 1) + result missing session_id (line 2)
        st = self.home / "ident_init_bad"
        base(st, call, [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": other, "tools": [], "_claude_worker_call_id": "c1"},
            {"type": "result", "is_error": False, "result": "r1",
             "_claude_worker_call_id": "c1"},
        ])
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual(sj["call_results"][0]["status"], "uncertain")
        self.assertIsNone(sj["call_results"][0]["result"])
        self.assertEqual(sj["results"], ["r1"])
        self.assertEqual(len(sj["unassigned_results"]), 1)
        dm = [x for x in sj["diagnostics"] if x["kind"] == "session_mismatch"]
        self.assertTrue(any(x["line"] == 1 and str(st / "events" / f"{sid}.jsonl") in x["file"]
                            for x in dm))

        # sessionId alias valid + result missing session_id -> accepted
        st = self.home / "ident_alias_ok"
        base(st, call, [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "sessionId": sid, "tools": [], "_claude_worker_call_id": "c1"},
            {"type": "result", "is_error": False, "result": "r1",
             "_claude_worker_call_id": "c1"},
        ])
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual(sj["call_results"][0]["status"], "matched")
        self.assertEqual(sj["call_results"][0]["result"], "r1")
        self.assertEqual(sj.get("diagnostics", []), [])

        # result session_id and sessionId contradict each other on line 2
        st = self.home / "ident_result_conflict"
        base(st, call, [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": [], "_claude_worker_call_id": "c1"},
            {"type": "result", "is_error": False, "result": "r1",
             "session_id": sid, "sessionId": other,
             "_claude_worker_call_id": "c1"},
        ])
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        r = self.run_cw(["show", sid, "--json"], env_extra=env)
        sj = self.strict_json(r.stdout)
        self.assertEqual(sj["call_results"][0]["status"], "uncertain")
        self.assertEqual(sj["results"], ["r1"])
        dm = [x for x in sj["diagnostics"] if x["kind"] == "session_mismatch"]
        self.assertTrue(any(x["line"] == 2 for x in dm))
        # call record identity mismatch on calls.jsonl line 2
        st = self.home / "ident_call_bad"
        (st / "events").mkdir(parents=True)
        unrelated = dict(call, call_id="u1", session_id=other, task="unrelated")
        bad_call = dict(call, call_id="c5", session_id=other)  # + resume_of sid
        bad_call["resume_of"] = sid
        (st / "calls.jsonl").write_text(
            json.dumps(unrelated) + "\n" + json.dumps(bad_call) + "\n",
            encoding="utf-8")
        (st / "events" / f"{sid}.jsonl").write_text(
            "\n".join(json.dumps(x) for x in [
                {"type": "system", "subtype": "init", "cwd": str(self.dirA),
                 "sessionId": sid, "tools": [], "_claude_worker_call_id": "c5"},
                {"type": "result", "is_error": False, "result": "r5",
                 "_claude_worker_call_id": "c5"},
            ]) + "\n", encoding="utf-8")
        env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual(len(sj["calls"]), 1)
        self.assertEqual(sj["call_results"][0]["status"], "uncertain")
        self.assertEqual(sj["results"], ["r5"])
        self.assertEqual(len(sj["unassigned_results"]), 1)
        cd = [x for x in sj["diagnostics"]
              if x["kind"] == "session_mismatch"
              and x["file"].endswith("calls.jsonl")]
        self.assertTrue(any(x["line"] == 2 for x in cd))

    def test_legacy_minimum_evidence_requirements(self):
        sid = "94949494-1111-2222-3333-444444444444"
        missing = object()

        def run_case(name, call_mod=None, init_mod=None, result_mod=None,
                     meta_mod=None, meta_present=True, init_present=True):
            def mutate(base, mod):
                d = dict(base)
                for k, v in (mod or {}).items():
                    if v is missing:
                        d.pop(k, None)
                    else:
                        d[k] = v
                return d

            st = self.home / f"legacy_min_{name}"
            (st / "events").mkdir(parents=True)
            if meta_present:
                (st / "sessions").mkdir()
                meta = {"session_id": sid, "original_cwd": str(self.dirA),
                        "created": "x", "updated": "y", "call_ids": ["c1"]}
                meta = mutate(meta, meta_mod)
                (st / "sessions" / f"{sid}.json").write_text(
                    json.dumps(meta), encoding="utf-8")
            call = {"call_id": "c1", "caller": "x", "cwd": str(self.dirA),
                    "task": "T1", "session_id": sid, "ok": True,
                    "is_error": False, "result_chars": 2, "resume_of": sid}
            (st / "calls.jsonl").write_text(
                json.dumps(mutate(call, call_mod)) + "\n", encoding="utf-8")
            lines = []
            if init_present:
                init = {"type": "system", "subtype": "init",
                        "cwd": str(self.dirA), "session_id": sid, "tools": []}
                lines.append(json.dumps(mutate(init, init_mod)))
            res = {"type": "result", "is_error": False, "result": "ok",
                   "session_id": sid}
            lines.append(json.dumps(mutate(res, result_mod)))
            (st / "events" / f"{sid}.jsonl").write_text(
                "\n".join(lines) + "\n", encoding="utf-8")
            env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
            return self.strict_json(self.run_cw(["show", sid, "--json"],
                                                env_extra=env).stdout)

        # positive control: all required evidence present
        sj = run_case("positive")
        self.assertEqual(sj["call_results"][0]["status"], "matched")
        self.assertEqual(sj["call_results"][0]["result"], "ok")
        self.assertEqual(sj["unassigned_results"], [])

        uncertain_cases = {
            "no_meta_file": {"meta_present": False},
            "meta_no_call_ids": {"meta_mod": {"call_ids": missing}},
            "meta_wrong_call_ids": {"meta_mod": {"call_ids": ["other"]}},
            "no_init": {"init_present": False},
            "missing_result_chars": {"call_mod": {"result_chars": missing}},
            "wrong_result_chars": {"call_mod": {"result_chars": 3}},
            "missing_is_error": {"call_mod": {"is_error": missing}},
            "missing_ok": {"call_mod": {"ok": missing}},
            "missing_cwd": {"call_mod": {"cwd": missing}},
            "init_missing_cwd": {"init_mod": {"cwd": missing}},
            "result_missing_sid": {"result_mod": {"session_id": missing}},
            "call_missing_sid": {"call_mod": {"session_id": missing}},
            "call_bad_sid": {"call_mod": {"session_id": "other-session"}},
        }
        for name, kwargs in uncertain_cases.items():
            with self.subTest(case=name):
                sj = run_case(name, **kwargs)
                self.assertEqual(sj["results"], ["ok"])
                self.assertEqual(sj["call_results"][0]["status"], "uncertain")
                self.assertIsNone(sj["call_results"][0]["result"])
                self.assertEqual(len(sj["unassigned_results"]), 1)
                self.assertEqual(sj["unassigned_results"][0]["result"], "ok")

    def test_append_pure_cr_and_crlf_no_false_warning(self):
        sid = "95959595-1111-2222-3333-444444444444"
        old_recs = [
            {"call_id": "old1", "caller": "old", "cwd": str(self.dirA),
             "task": "old1", "session_id": sid, "ok": True,
             "is_error": False},
            {"call_id": "old2", "caller": "old", "cwd": str(self.dirA),
             "task": "old2", "session_id": sid, "ok": True,
             "is_error": False},
        ]
        for style, sep in (("cr", b"\r"), ("crlf", b"\r\n")):
            with self.subTest(style=style):
                st = self.home / f"newline_{style}_calls"
                st.mkdir()
                data = sep.join(json.dumps(x).encode() for x in old_recs) + sep
                (st / "calls.jsonl").write_bytes(data)
                env = {"CLAUDE_WORKER_STATE_DIR": str(st)}
                r = self.run_cw(["run", "--cwd", str(self.dirA), "ECHO:new"],
                                env_extra=env)
                self.assertEqual(r.returncode, 0, r.stderr)
                d = self.strict_json(r.stdout)
                self.assertTrue(d["ok"])
                self.assertTrue(d["audit_ok"], d)
                self.assertIsNone(d["audit_error"])
                self.assertNotIn("audit warning", r.stderr)
                raw = (st / "calls.jsonl").read_bytes()
                if style == "cr":
                    self.assertNotIn(b"\n", raw)
                else:
                    self.assertIn(b"\r\n", raw)
                parts = [x for x in raw.split(sep) if x]
                self.assertEqual(len(parts), 3)
                recs = [self.strict_json(x.decode("utf-8")) for x in parts]
                self.assertEqual([x["task"] for x in recs],
                                 ["old1", "old2", "ECHO:new"])
                lj = self.strict_json(self.run_cw(["list", "--json"],
                                                  env_extra=env).stdout)
                self.assertEqual(lj["count"], 3)

                # events file with the same newline style
                ste = self.home / f"newline_{style}_events"
                (ste / "events").mkdir(parents=True)
                (ste / "sessions").mkdir()
                evs = [
                    {"type": "system", "subtype": "init",
                     "cwd": str(self.dirA), "session_id": sid, "tools": []},
                    {"type": "result", "is_error": False, "result": "oldres",
                     "session_id": sid},
                ]
                (ste / "events" / f"{sid}.jsonl").write_bytes(
                    sep.join(json.dumps(x).encode() for x in evs) + sep)
                (ste / "sessions" / f"{sid}.json").write_text(json.dumps({
                    "session_id": sid, "original_cwd": str(self.dirA),
                    "created": "x", "updated": "y", "call_ids": ["old"],
                    "add_dirs": []}), encoding="utf-8")
                env_e = {"CLAUDE_WORKER_STATE_DIR": str(ste)}
                r2 = self.run_cw(["resume", sid, "ECHO:newres"], env_extra=env_e)
                self.assertEqual(r2.returncode, 0, r2.stderr)
                d2 = self.strict_json(r2.stdout)
                self.assertTrue(d2["ok"])
                self.assertTrue(d2["audit_ok"], d2)
                self.assertIsNone(d2["audit_error"])
                self.assertNotIn("audit warning", r2.stderr)
                raw_e = (ste / "events" / f"{sid}.jsonl").read_bytes()
                if style == "cr":
                    self.assertNotIn(b"\n", raw_e)
                else:
                    self.assertIn(b"\r\n", raw_e)
                ev_parts = [x for x in raw_e.split(sep) if x]
                for part in ev_parts:
                    self.strict_json(part.decode("utf-8"))
                sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                                  env_extra=env_e).stdout)
                self.assertEqual(sj["results"], ["oldres", "newres"])


class TestReliabilityV128(Base):
    @staticmethod
    def strict_json(text):
        def bad(x):
            raise ValueError(f"non-finite JSON constant: {x}")
        return json.loads(text, parse_constant=bad)

    def make_state(self, name):
        st = self.home / name
        (st / "events").mkdir(parents=True)
        (st / "sessions").mkdir(parents=True)
        return st, {"CLAUDE_WORKER_STATE_DIR": str(st)}

    def test_meta_alias_duplicate_relative_and_multiline_lines(self):
        sid = "12812812-1111-2222-3333-444444444444"
        other = "12812813-1111-2222-3333-444444444444"
        # multi-line meta with contradictory aliases: reject, no worker, no overwrite,
        # diagnostic points at the physical line of the offending alias.
        st, env = self.make_state("v128_meta_alias_lines")
        mp = st / "sessions" / f"{sid}.json"
        raw = ('{\n'
               f'  "session_id": "{sid}",\n'
               f'  "sessionId": "{other}",\n'
               f'  "original_cwd": "{self.dirB}",\n'
               f'  "call_ids": [],\n'
               '  "add_dirs": []\n'
               '}\n')
        mp.write_text(raw, encoding="utf-8")
        before = mp.read_bytes()
        r = self.run_cw(["resume", sid, "ECHO:nope"], env_extra=env)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        d = self.parse(r)
        self.assertEqual(d["error_code"], "AUDIT_ERROR")
        self.assertIn("session_id", d["error"])
        self.assertIn("sessionId", d["error"])
        self.assertEqual(self.fake_entries(), [])
        self.assertEqual(mp.read_bytes(), before)
        rs = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertIsNone(rs["meta"])
        md = [x for x in rs.get("diagnostics", [])
              if x.get("kind") == "session_meta_invalid"]
        self.assertTrue(md)
        self.assertEqual(md[0]["line"], 3)
        self.assertIn("line 3", md[0]["message"])
        self.assertIn("line 2", md[0]["message"])
        # only wrong sessionId alias must be rejected too
        mp.write_text(json.dumps({"sessionId": other, "original_cwd": str(self.dirB),
                                  "call_ids": [], "add_dirs": [str(self.dirB)]}),
                      encoding="utf-8")
        r2 = self.run_cw(["resume", sid, "ECHO:nope2"], env_extra=env)
        self.assertEqual(r2.returncode, 2)
        d2 = self.parse(r2)
        self.assertEqual(d2["error_code"], "AUDIT_ERROR")
        self.assertIn("sessionId", d2["error"])
        self.assertEqual(self.fake_entries(), [])
        # duplicate identity key in multi-line meta: reject at duplicate line
        mp.write_text('{\n'
                      f'  "session_id": "{sid}",\n'
                      f'  "session_id": "{sid}",\n'
                      f'  "original_cwd": "{self.dirA}"\n'
                      '}\n', encoding="utf-8")
        before = mp.read_bytes()
        r3 = self.run_cw(["resume", sid, "ECHO:nope3"], env_extra=env)
        self.assertEqual(r3.returncode, 2)
        self.assertIn("duplicate", self.parse(r3)["error"])
        self.assertEqual(self.fake_entries(), [])
        self.assertEqual(mp.read_bytes(), before)
        rs3 = self.strict_json(self.run_cw(["show", sid, "--json"],
                                           env_extra=env).stdout)
        md3 = [x for x in rs3.get("diagnostics", [])
               if x.get("kind") == "session_meta_invalid"][0]
        self.assertEqual(md3["line"], 3)
        self.assertIn("line 3", md3["message"])
        # relative original_cwd rejected, diagnostic line located
        mp.write_text('{\n'
                      f'  "session_id": "{sid}",\n'
                      '  "original_cwd": "relative/dir"\n'
                      '}\n', encoding="utf-8")
        r4 = self.run_cw(["resume", sid, "ECHO:nope4"], env_extra=env)
        self.assertEqual(r4.returncode, 2)
        self.assertEqual(self.parse(r4)["error_code"], "AUDIT_ERROR")
        rs4 = self.strict_json(self.run_cw(["show", sid, "--json"],
                                           env_extra=env).stdout)
        md4 = [x for x in rs4.get("diagnostics", [])
               if x.get("kind") == "session_meta_invalid"][0]
        self.assertEqual(md4["line"], 3)
        self.assertIn("original_cwd", md4["message"])
        # valid sessionId-only historical alias accepted for resume
        mp.write_text(json.dumps({"sessionId": sid,
                                  "original_cwd": str(self.dirA),
                                  "call_ids": [], "add_dirs": []}),
                      encoding="utf-8")
        r5 = self.run_cw(["resume", sid, "ECHO:aliasok"], env_extra=env)
        self.assertEqual(r5.returncode, 0, r5.stdout + r5.stderr)
        d5 = self.parse(r5)
        self.assertTrue(d5["ok"], d5)
        self.assertEqual(d5["cwd"], str(self.dirA))
        self.assertEqual(len(self.fake_entries()), 1)

    def test_calls_identity_alias_contradiction_and_cwd_recovery(self):
        sid = "12822812-1111-2222-3333-444444444444"
        other = "12822813-1111-2222-3333-444444444444"
        # contradictory session_id/sessionId in calls.jsonl: show must not match;
        # cwd recovery must not adopt its cwd; diagnostic points at calls line.
        st, env = self.make_state("v128_calls_contradiction")
        (st / "events" / f"{sid}.jsonl").write_text("", encoding="utf-8")
        bad = {"call_id": "c1", "caller": "x", "cwd": str(self.dirB),
               "task": "T", "session_id": sid, "sessionId": other,
               "ok": True, "is_error": False, "result_chars": 2}
        (st / "calls.jsonl").write_text(json.dumps(bad) + "\n", encoding="utf-8")
        ev = [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": [], "_claude_worker_call_id": "c1"},
            {"type": "result", "is_error": False, "result": "ok",
             "session_id": sid, "_claude_worker_call_id": "c1"},
        ]
        (st / "events" / f"{sid}.jsonl").write_text(
            "\n".join(json.dumps(x) for x in ev) + "\n", encoding="utf-8")
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual(sj["call_results"][0]["status"], "uncertain")
        self.assertIsNone(sj["call_results"][0]["result"])
        self.assertEqual(sj["call_results"][0]["association_source"], "unverified")
        self.assertEqual(len(sj["unassigned_results"]), 1)
        cd = [x for x in sj.get("diagnostics", [])
              if x.get("kind") == "session_mismatch"
              and x["file"].endswith("calls.jsonl")]
        self.assertTrue(cd)
        self.assertEqual(cd[0]["line"], 1)
        self.assertIn("sessionId", cd[0]["message"])
        (st / "events" / f"{sid}.jsonl").write_text("", encoding="utf-8")
        r = self.run_cw(["resume", sid, "ECHO:nope"], env_extra=env)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(self.parse(r)["error_code"], "INVALID_CWD")
        self.assertEqual(self.fake_entries(), [])
        # valid sessionId-only call record can recover historical cwd when no meta
        st2, env2 = self.make_state("v128_calls_alias_cwd")
        (st2 / "events" / f"{sid}.jsonl").write_text("", encoding="utf-8")
        good = dict(bad, sessionId=None)
        good.pop("session_id")
        good["sessionId"] = sid
        good["cwd"] = str(self.dirA)
        good["original_cwd"] = str(self.dirA)
        (st2 / "calls.jsonl").write_text(json.dumps(good) + "\n", encoding="utf-8")
        r2 = self.run_cw(["resume", sid, "ECHO:aliasok"], env_extra=env2)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        d2 = self.parse(r2)
        self.assertTrue(d2["ok"], d2)
        self.assertEqual(d2["cwd"], str(self.dirA))
        # duplicate identity key in calls.jsonl is skipped with physical line diag
        st3, env3 = self.make_state("v128_calls_dupkey")
        good_line = json.dumps({"call_id": "cok", "caller": "x",
                                "cwd": str(self.dirA), "task": "ok",
                                "session_id": sid, "ok": True, "is_error": False,
                                "result_chars": 1})
        dup_line = ('{"call_id": "cdup", "caller": "x", "task": "dup", '
                    f'"session_id": "{sid}", "session_id": "{sid}", '
                    '"ok": true, "is_error": false, "result_chars": 1}')
        (st3 / "calls.jsonl").write_text(good_line + "\n" + dup_line + "\n",
                                         encoding="utf-8")
        lj = self.strict_json(self.run_cw(["list", "--json", "--limit", "10"],
                                          env_extra=env3).stdout)
        self.assertEqual(lj["count"], 1)
        dd = [x for x in lj.get("diagnostics", [])
              if x.get("kind") == "duplicate_identity_key"]
        self.assertTrue(dd)
        self.assertEqual(dd[0]["line"], 2)
        self.assertIn("session_id", dd[0]["message"])
        self.assertIn("duplicate_identity_key", dd[0]["kind"])

    def test_duplicate_inherited_call_id_order_independent_and_sources(self):
        sid = "12832812-1111-2222-3333-444444444444"
        results = {}
        for order_name, pair in (("ab", ["RA", "XX"]), ("ba", ["XX", "RA"])):
            st, env = self.make_state(f"v128_dup_inherit_{order_name}")
            call = {"call_id": "A", "caller": "x", "cwd": str(self.dirA),
                    "task": "T", "session_id": sid, "ok": True,
                    "is_error": False, "result_chars": 2}
            (st / "calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
            (st / "sessions" / f"{sid}.json").write_text(json.dumps({
                "session_id": sid, "original_cwd": str(self.dirA),
                "call_ids": ["A"]}), encoding="utf-8")
            lines = []
            for value in pair:
                lines.append({"type": "system", "subtype": "init",
                              "cwd": str(self.dirA), "session_id": sid,
                              "tools": [], "_claude_worker_call_id": "A"})
                lines.append({"type": "result", "is_error": False,
                              "result": value, "session_id": sid})
            (st / "events" / f"{sid}.jsonl").write_text(
                "\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
            sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                              env_extra=env).stdout)
            self.assertEqual([(c["status"], c["result"], c["association_source"])
                              for c in sj["call_results"]],
                             [("uncertain", None, "unverified")])
            self.assertEqual(sorted(u["result"] for u in sj["unassigned_results"]),
                             ["RA", "XX"])
            self.assertTrue(all(not u["verified"]
                                for u in sj["unassigned_results"]))
            diags = [d for d in sj.get("diagnostics", [])
                     if d.get("kind") == "result_conflict"]
            result_lines = sorted(d["line"] for d in diags
                                  if d["file"].endswith(".jsonl")
                                  and not d["file"].endswith("calls.jsonl"))
            self.assertEqual(result_lines, [2, 4])
            msg = diags[0]["message"]
            self.assertIn("line 2", msg)
            self.assertIn("line 4", msg)
            self.assertIn("line 1", msg)
            # text view must not pair the result as matched
            rt = self.run_cw(["show", sid, "--text"], env_extra=env).stdout
            pairs = []
            tlines = rt.split("\n")
            for li, line in enumerate(tlines):
                if line.startswith("   task: "):
                    pairs.append(tlines[li + 1])
            self.assertTrue(pairs)
            self.assertTrue(all("关联不确定" in x for x in pairs))
            self.assertTrue(all("result: RA" not in x and "result: XX" not in x
                                for x in pairs))
            self.assertIn("无法确认归属", rt)
            results[order_name] = (sj["call_results"][0]["status"],
                                   sorted(u["result"] for u in sj["unassigned_results"]))
        self.assertEqual(results["ab"], results["ba"])

        # explicit call_id result plus an inherited result for the same call
        # are one unified candidate group: both stay unassigned.
        st, env = self.make_state("v128_explicit_inherited_conflict")
        call = {"call_id": "A", "caller": "x", "cwd": str(self.dirA),
                "task": "T", "session_id": sid, "ok": True,
                "is_error": False, "result_chars": 2}
        (st / "calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
        ev = [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": [], "_claude_worker_call_id": "A"},
            {"type": "result", "is_error": False, "result": "R1",
             "session_id": sid, "_claude_worker_call_id": "A"},
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": [], "_claude_worker_call_id": "A"},
            {"type": "result", "is_error": False, "result": "R2",
             "session_id": sid},
        ]
        (st / "events" / f"{sid}.jsonl").write_text(
            "\n".join(json.dumps(x) for x in ev) + "\n", encoding="utf-8")
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual(sj["call_results"][0]["status"], "uncertain")
        self.assertIsNone(sj["call_results"][0]["result"])
        self.assertEqual(sorted(u["result"] for u in sj["unassigned_results"]),
                         ["R1", "R2"])
        # association sources for a clean explicit / inherited / legacy match
        st, env = self.make_state("v128_sources")
        calls = [
            {"call_id": "c1", "caller": "x", "cwd": str(self.dirA), "task": "T1",
             "session_id": sid, "ok": True, "is_error": False, "result_chars": 2},
            {"call_id": "c2", "caller": "x", "cwd": str(self.dirA), "task": "T2",
             "session_id": sid, "ok": True, "is_error": False, "result_chars": 2},
        ]
        (st / "calls.jsonl").write_text(
            "\n".join(json.dumps(x) for x in calls) + "\n", encoding="utf-8")
        ev = [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": [], "_claude_worker_call_id": "c1"},
            {"type": "result", "is_error": False, "result": "r1",
             "session_id": sid, "_claude_worker_call_id": "c1"},
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": [], "_claude_worker_call_id": "c2"},
            {"type": "result", "is_error": False, "result": "r2",
             "session_id": sid},
        ]
        (st / "events" / f"{sid}.jsonl").write_text(
            "\n".join(json.dumps(x) for x in ev) + "\n", encoding="utf-8")
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual([c["status"] for c in sj["call_results"]],
                         ["matched", "matched"])
        self.assertEqual([c["association_source"] for c in sj["call_results"]],
                         ["explicit_call_id", "init_call_id_inherited"])
        # legacy inferred source
        st, env = self.make_state("v128_source_legacy")
        (st / "sessions" / f"{sid}.json").write_text(json.dumps({
            "session_id": sid, "original_cwd": str(self.dirA),
            "call_ids": ["c1"]}), encoding="utf-8")
        call = {"call_id": "c1", "caller": "x", "cwd": str(self.dirA),
                "task": "T", "session_id": sid, "ok": True,
                "is_error": False, "result_chars": 2}
        (st / "calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
        ev = [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": []},
            {"type": "result", "is_error": False, "result": "r1",
             "session_id": sid},
        ]
        (st / "events" / f"{sid}.jsonl").write_text(
            "\n".join(json.dumps(x) for x in ev) + "\n", encoding="utf-8")
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertEqual(sj["call_results"][0]["status"], "matched")
        self.assertEqual(sj["call_results"][0]["association_source"],
                         "legacy_inferred")

    def test_p0_5_corrupt_boundary_breaks_inheritance_and_equal_legacy_swap(self):
        sid = "14051405-1111-2222-3333-444444444444"

        def run_show(st, env):
            return self.strict_json(self.run_cw(["show", sid, "--json"],
                                                env_extra=env).stdout)

        base_call = {"call_id": "A", "caller": "x", "cwd": str(self.dirA),
                     "task": "T", "session_id": sid, "ok": True,
                     "is_error": False, "result_chars": 2}
        init_a = json.dumps({"type": "system", "subtype": "init",
                             "cwd": str(self.dirA), "session_id": sid,
                             "tools": [], "_claude_worker_call_id": "A"})
        rb = json.dumps({"type": "result", "is_error": False, "result": "RB",
                         "session_id": sid})
        corrupt_variants = {
            "duplicate_identity_key_init": (
                ('{"type":"system","subtype":"init","cwd":"%s",'
                 f'"session_id":"{sid}","session_id":"{sid}",'
                 '"_claude_worker_call_id":"B"}' % str(self.dirA)).encode("utf-8")),
            "invalid_utf8_init_like": (
                b'{"type":"system","subtype":"init","cwd":"/tmp/x","note":"bad\xff",'
                + b'"session_id":"' + sid.encode() + b'"}' ),
            "truncated_json_init_like": (
                '{"type":"system","subtype":"init","cwd":"/tmp/x",'
                '"session_id":"' + sid + '"').encode("utf-8"),
        }
        for name, corrupt in corrupt_variants.items():
            with self.subTest(case=name):
                st, env = self.make_state(f"v140_p05_{name}")
                (st / "calls.jsonl").write_text(json.dumps(base_call) + "\n",
                                                encoding="utf-8")
                (st / "events" / f"{sid}.jsonl").write_bytes(
                    (init_a + "\n").encode() + corrupt + b"\n" + (rb + "\n").encode())
                sj = run_show(st, env)
                self.assertEqual(sj["results"], ["RB"])
                cr = sj["call_results"][0]
                self.assertEqual(cr["status"], "uncertain")
                self.assertIsNone(cr["result"])
                self.assertFalse(cr["verified"])
                self.assertEqual(len(sj["unassigned_results"]), 1)
                u = sj["unassigned_results"][0]
                self.assertEqual(u["result"], "RB")
                self.assertFalse(u["verified"])
                self.assertIn("无法可靠关联", u["reason"])
                self.assertTrue(any(d.get("boundary_effect") ==
                                    "init_call_id_inheritance_interrupted"
                                    for d in sj.get("diagnostics", [])))

        # legal control: clean init/result inheritance still matches
        st, env = self.make_state("v140_p05_legal_control")
        (st / "calls.jsonl").write_text(json.dumps(base_call) + "\n", encoding="utf-8")
        (st / "events" / f"{sid}.jsonl").write_text(
            (init_a + "\n" +
             json.dumps({"type": "result", "is_error": False, "result": "RA",
                         "session_id": sid}) + "\n"), encoding="utf-8")
        sj = run_show(st, env)
        self.assertEqual(sj["call_results"][0]["status"], "matched")
        self.assertEqual(sj["call_results"][0]["result"], "RA")
        self.assertTrue(sj["call_results"][0]["verified"])
        self.assertEqual(sj["call_results"][0]["association_source"],
                         "init_call_id_inherited")

        # equal-length legacy segments swapped: evidence admits both mappings
        calls = [
            {"call_id": "c1", "caller": "x", "cwd": str(self.dirA), "task": "T1",
             "session_id": sid, "ok": True, "is_error": False, "result_chars": 2},
            {"call_id": "c2", "caller": "x", "cwd": str(self.dirA), "task": "T2",
             "session_id": sid, "ok": True, "is_error": False, "result_chars": 2},
        ]
        for swapped in (False, True):
            with self.subTest(legacy_swapped=swapped):
                st, env = self.make_state(f"v140_p05_legacy_swap_{swapped}")
                (st / "calls.jsonl").write_text(
                    "\n".join(json.dumps(c) for c in calls) + "\n", encoding="utf-8")
                (st / "sessions" / f"{sid}.json").write_text(json.dumps({
                    "session_id": sid, "original_cwd": str(self.dirA),
                    "call_ids": ["c1", "c2"]}), encoding="utf-8")
                segs = [
                    [{"type": "system", "subtype": "init", "cwd": str(self.dirA),
                      "session_id": sid, "tools": []},
                     {"type": "result", "is_error": False, "result": "RA",
                      "session_id": sid}],
                    [{"type": "system", "subtype": "init", "cwd": str(self.dirA),
                      "session_id": sid, "tools": []},
                     {"type": "result", "is_error": False, "result": "RB",
                      "session_id": sid}],
                ]
                if swapped:
                    segs = [segs[1], segs[0]]
                flat = segs[0] + segs[1]
                (st / "events" / f"{sid}.jsonl").write_text(
                    "\n".join(json.dumps(x) for x in flat) + "\n", encoding="utf-8")
                sj = run_show(st, env)
                self.assertEqual([x["status"] for x in sj["call_results"]],
                                 ["uncertain", "uncertain"])
                self.assertTrue(all(not x["verified"] for x in sj["call_results"]))
                self.assertEqual(sorted(u["result"] for u in sj["unassigned_results"]),
                                 ["RA", "RB"])
                self.assertTrue(all(not u["verified"] for u in sj["unassigned_results"]))
                self.assertTrue(any(d["kind"] == "result_conflict"
                                    for d in sj.get("diagnostics", [])))

        # equal-length legacy segments with unique length/cwd evidence still match
        st, env = self.make_state("v140_p05_legacy_unique")
        calls_u = [dict(calls[0]), dict(calls[1])]
        calls_u[1]["result_chars"] = 3
        (st / "calls.jsonl").write_text(
            "\n".join(json.dumps(c) for c in calls_u) + "\n", encoding="utf-8")
        (st / "sessions" / f"{sid}.json").write_text(json.dumps({
            "session_id": sid, "original_cwd": str(self.dirA),
            "call_ids": ["c1", "c2"]}), encoding="utf-8")
        flat = [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": []},
            {"type": "result", "is_error": False, "result": "RA",
             "session_id": sid},
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid, "tools": []},
            {"type": "result", "is_error": False, "result": "RBB",
             "session_id": sid},
        ]
        (st / "events" / f"{sid}.jsonl").write_text(
            "\n".join(json.dumps(x) for x in flat) + "\n", encoding="utf-8")
        sj = run_show(st, env)
        self.assertEqual([x["status"] for x in sj["call_results"]],
                         ["matched", "matched"])
        self.assertEqual([x["result"] for x in sj["call_results"]], ["RA", "RBB"])

    def test_p2_1_multiline_meta_physical_lines_nested_arrays_and_newlines(self):
        sid = "14021402-1111-2222-3333-444444444444"
        other = "14021403-1111-2222-3333-444444444444"
        for nl_name, nl in (("lf", "\n"), ("crlf", "\r\n"), ("cr", "\r")):
            with self.subTest(newline=nl_name):
                st, env = self.make_state(f"v140_p21_{nl_name}")
                mp = st / "sessions" / f"{sid}.json"
                lines = [
                    "{",
                    '  "add_dirs": [',
                    '    "/tmp/a",',
                    '    {"nested": [1, 2, {"u": "\\u4e2d\\u6587"}]},',
                    '    "/tmp/b"',
                    "  ],",
                    f'  "session_id": "{other}",',
                    f'  "original_cwd": "{self.dirA}"',
                    "}",
                ]
                mp.write_bytes((nl.join(lines) + nl).encode("utf-8"))
                self.assertEqual(mp.read_bytes().decode("utf-8").split(nl)[6],
                                 f'  "session_id": "{other}",')
                (st / "events" / f"{sid}.jsonl").write_text(
                    json.dumps({"type": "system", "subtype": "init",
                                "cwd": str(self.dirA), "session_id": sid,
                                "tools": []}) + "\n", encoding="utf-8")
                r = self.run_cw(["show", sid, "--json"], env_extra=env)
                sj = self.strict_json(r.stdout)
                self.assertIsNone(sj["meta"])
                md = [x for x in sj.get("diagnostics", [])
                      if x.get("kind") == "session_meta_invalid"][0]
                self.assertEqual(md["line"], 7)
                self.assertIn("line 7", md["message"])
                rr = self.run_cw(["resume", sid, "ECHO:x"], env_extra=env)
                self.assertEqual(rr.returncode, 2)
                self.assertEqual(self.parse(rr)["error_code"], "AUDIT_ERROR")
                self.assertEqual(len(self.fake_entries()), 0)
        # duplicate identity key after nested array: exact duplicate line
        st, env = self.make_state("v140_p21_dup")
        mp = st / "sessions" / f"{sid}.json"
        lines = [
            "{",
            '  "add_dirs": [',
            '    ["nested", ["deep", {"k": "v"}]]',
            "  ],",
            f'  "session_id": "{sid}",',
            f'  "session_id": "{sid}",',
            f'  "original_cwd": "{self.dirA}"',
            "}",
        ]
        mp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        (st / "events" / f"{sid}.jsonl").write_text("", encoding="utf-8")
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        md = [x for x in sj.get("diagnostics", [])
              if x.get("kind") == "session_meta_invalid"][0]
        self.assertEqual(md["line"], 6)
        self.assertIn("line 6", md["message"])
        # escaped field name / whitespace before identity field
        st, env = self.make_state("v140_p21_escape")
        mp = st / "sessions" / f"{sid}.json"
        lines = [
            "{",
            '  "add_dirs": [',
            '    "/tmp/x"',
            "  ],",
            '  "session\\u005fid": "' + sid + '",',
            '  "original_cwd": "' + str(self.dirA) + '"',
            "}",
        ]
        mp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertIsNotNone(sj["meta"])
        self.assertFalse(sj.get("diagnostics"))
        # duplicate identity-like keys nested inside an add_dirs entry are not
        # top-level meta identity duplicates (must not reject or misreport line)
        st, env = self.make_state("v140_p21_nested_dup")
        mp = st / "sessions" / f"{sid}.json"
        lines = [
            "{",
            '  "add_dirs": [{"session_id": "x", "session_id": "y"}],',
            f'  "session_id": "{sid}",',
            f'  "original_cwd": "{self.dirA}"',
            "}",
        ]
        mp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        self.assertIsNotNone(sj["meta"])
        self.assertFalse(any(d.get("kind") == "session_meta_invalid"
                             for d in sj.get("diagnostics", [])))

    def test_event_writer_new_file_flock_failure_leaves_no_empty_file(self):
        st = self.home / "v128_flock_new"
        m = load_module(self.home, state=st)
        sid = "12842812-1111-2222-3333-444444444444"
        (st / "events").mkdir(parents=True)
        evp = st / "events" / f"{sid}.jsonl"
        with mock.patch.object(m.fcntl, "flock",
                               side_effect=OSError("simulated lock failure")):
            w = m.EventWriter(dict(m.DEFAULT_CONFIG), sid=sid, call_id="cid")
            w.write('{"type":"result","result":"x"}', sid_hint=sid)
            self.assertIsNone(w.fh)
            self.assertIn("cannot lock events file", w.last_error or "")
            self.assertFalse(evp.exists())
            w.close()
            self.assertFalse(evp.exists())


    def test_p2_diagnostic_positions_duplicate_event_keys_and_unknown_line(self):
        sid = "12852812-1111-2222-3333-444444444444"
        st, env = self.make_state("v128_diag_positions")
        mp = st / "sessions" / f"{sid}.json"
        # malformed JSON has no fabricated line number; message says line unknown
        mp.write_text('{\n  "session_id": "x",\n  broken\n}\n', encoding="utf-8")
        (st / "events" / f"{sid}.jsonl").write_text(
            json.dumps({"type": "system", "subtype": "init", "cwd": str(self.dirA),
                        "session_id": sid, "tools": []}) + "\n", encoding="utf-8")
        rs = self.strict_json(self.run_cw(["show", sid, "--json"], env_extra=env).stdout)
        md = [x for x in rs.get("diagnostics", [])
              if x.get("kind") == "session_meta_invalid"][0]
        self.assertIsNone(md["line"])
        self.assertIn("line unknown", md["message"])
        # duplicate JSON identity key in events line 3 is rejected/skipped with physical line
        mp.unlink()
        ev_lines = [
            json.dumps({"type": "system", "subtype": "init", "cwd": str(self.dirA),
                        "session_id": sid, "tools": [], "_claude_worker_call_id": "c1"}),
            json.dumps({"type": "result", "is_error": False, "result": "ok",
                        "session_id": sid, "_claude_worker_call_id": "c1"}),
            ('{"type":"result","is_error":false,"result":"bad",'
             f'"session_id":"{sid}","session_id":"{sid}",'
             '"_claude_worker_call_id":"c1"}'),
        ]
        (st / "events" / f"{sid}.jsonl").write_text(
            "\n".join(ev_lines) + "\n", encoding="utf-8")
        call = {"call_id": "c1", "caller": "x", "cwd": str(self.dirA),
                "task": "T", "session_id": sid, "ok": True,
                "is_error": False, "result_chars": 2}
        (st / "calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
        sj = self.strict_json(self.run_cw(["show", sid, "--json"],
                                          env_extra=env).stdout)
        dup = [x for x in sj.get("diagnostics", [])
               if x.get("kind") == "duplicate_identity_key"]
        self.assertTrue(dup)
        self.assertEqual(dup[0]["line"], 3)
        self.assertIn("session_id", dup[0]["message"])
        # valid result on line 2 still aligns
        self.assertEqual(sj["results"], ["ok"])
        self.assertEqual(sj["call_results"][0]["status"], "matched")
        self.assertEqual(sj["call_results"][0]["association_source"], "explicit_call_id")
        # cross-file event/call conflict diagnostic names both physical lines and field
        call_bad = dict(call, session_id="12852813-1111-2222-3333-444444444444")
        (st / "calls.jsonl").write_text(
            json.dumps(call) + "\n" + json.dumps(call_bad) + "\n", encoding="utf-8")
        sj2 = self.strict_json(self.run_cw(["show", sid, "--json"],
                                           env_extra=env).stdout)
        self.assertTrue(any(x.get("kind") == "session_mismatch"
                            and x["file"].endswith("calls.jsonl")
                            and x.get("line") == 2 and "session_id" in x["message"]
                            for x in sj2.get("diagnostics", [])))
        # legacy positional rejection diagnostic points at events result physical line
        st2, env2 = self.make_state("v128_crossfile")
        sid2 = "12852814-1111-2222-3333-444444444444"
        call2 = dict(call, call_id="c2", session_id=sid2, result_chars=2)
        (st2 / "calls.jsonl").write_text(json.dumps(call2) + "\n", encoding="utf-8")
        ev2 = "\n".join(json.dumps(x) for x in [
            {"type": "system", "subtype": "init", "cwd": str(self.dirA),
             "session_id": sid2, "tools": [], "_claude_worker_call_id": "c2"},
            {"type": "result", "is_error": False, "result": "r2",
             "session_id": "12852815-1111-2222-3333-444444444444",
             "_claude_worker_call_id": "c2"},
        ]) + "\n"
        (st2 / "events" / f"{sid2}.jsonl").write_text(ev2, encoding="utf-8")
        sj3 = self.strict_json(self.run_cw(["show", sid2, "--json"],
                                           env_extra=env2).stdout)
        self.assertEqual(sj3["call_results"][0]["status"], "uncertain")
        diags = [x for x in sj3.get("diagnostics", [])
                 if x.get("kind") in ("session_mismatch", "legacy_validation_failed")]
        cross = [x for x in diags if x["line"] == 2
                 and x["file"].endswith(f"{sid2}.jsonl")]
        self.assertTrue(cross)
        self.assertTrue(any("session_id" in x["message"]
                            and "calls.jsonl line 1" in x["message"]
                            and "init line 1" in x["message"] for x in cross))


class TestDocsContract(unittest.TestCase):
    def test_research_workflow_triggers_references_and_boundaries(self):
        skill = REAL_SKILL.read_text(encoding="utf-8")
        meta = REAL_OPENAI.read_text(encoding="utf-8")
        readme = (REPO / "README.md").read_text(encoding="utf-8")
        privacy = (REPO / "PRIVACY.md").read_text(encoding="utf-8")
        refs = {p.name: p.read_text(encoding="utf-8")
                for p in sorted(REAL_REFS.glob("*.md"))}
        self.assertIn("research-workflows.md", refs)
        self.assertIn("cfd-monitoring.md", refs)
        for name in ("research-workflows.md", "cfd-monitoring.md"):
            self.assertIn(f"references/{name}", skill)
        combined = "\n".join([skill, meta, readme, refs["research-workflows.md"]])
        for term in ("文献比较", "理论推导", "量纲", "科研代码", "数据质量",
                     "实验设计", "论文审稿", "竞争性假设", "项目整理", "持续监测",
                     "CFD", "OpenFOAM", "hy2Foam"):
            self.assertIn(term, combined)
        for term in ("事实", "推断", "假设", "未知", "证据", "页码", "字段",
                     "版本", "权威来源", "反例", "遗漏变量", "可检验预测",
                     "不设", "只读", "权限", "未验证", "需宿主配合"):
            self.assertIn(term, skill)
        self.assertIn("低", skill)
        self.assertIn("极高", skill)
        self.assertIn("写作草稿", skill)
        # Monitoring docs must not make an absolute no-loss promise.
        for txt in (skill, readme, privacy, refs["cfd-monitoring.md"]):
            self.assertNotIn("绝不丢数据", txt)
        self.assertIn("缺失", skill)
        self.assertIn("不提供绝对无丢失保证", readme)
        # Installer deploys references to both skill copies and docs next to config.
        installer = (REPO / "install.sh").read_text(encoding="utf-8")
        self.assertIn("references/*.md", installer)
        self.assertIn(".agents/skills/claude-worker", installer)
        self.assertIn(".claude/skills/claude-worker", installer)
        self.assertIn("PRIVACY.md", installer)


class TestMonitor(Base):
    def setUp(self):
        super().setUp()
        self.case = self.root / "case"
        self.case.mkdir()
        self._monitor_cleanup = []
        self.addCleanup(self._cleanup_monitors)

    def _cleanup_monitors(self):
        for state_dir, mid in self._monitor_cleanup:
            stp = Path(state_dir) / "monitors" / mid / "state.json"
            try:
                st = json.loads(stp.read_text(encoding="utf-8"))
                pid = st.get("daemon_pid")
            except Exception:
                pid = None
            if pid:
                try:
                    cmd = Path(f"/proc/{int(pid)}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace")
                    if "__daemon" in cmd and mid in cmd:
                        os.kill(int(pid), signal.SIGKILL)
                except Exception:
                    pass
            # also remove any daemon started from state even if pid changed
        time.sleep(0.03)

    def mon(self, *args, timeout=25):
        r = self.run_cw(["monitor"] + list(args) + ["--json"], timeout=timeout)
        try:
            d = json.loads(r.stdout)
        except Exception:
            self.fail(f"monitor stdout not JSON: rc={r.returncode} out={r.stdout[:800]!r} err={r.stderr[:800]!r}")
        return r, d

    def start_mon(self, mid, log, *extra, interval="0.08", report_interval="20",
                  control="0.03", duration="30"):
        args = ["start", "--id", mid, "--cwd", str(self.case), "--log", str(log),
                "--interval-s", interval, "--report-interval-s", report_interval,
                "--control-poll-s", control, "--duration-s", duration]
        args += list(extra)
        r, d = self.mon(*args)
        self.assertEqual(r.returncode, 0, f"{d}\n{d.get('error')}")
        self._monitor_cleanup.append((self.state, mid))
        return d

    def state_of(self, mid):
        p = self.state / "monitors" / mid / "state.json"
        return json.loads(p.read_text(encoding="utf-8"))

    def wait_for(self, pred, timeout=6.0, msg="condition"):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                last = pred()
                if last:
                    return last
            except Exception as e:
                last = e
            time.sleep(0.04)
        self.fail(f"timeout waiting for {msg}; last={last!r}")

    def append_bytes(self, path, data):
        with open(path, "ab") as fh:
            fh.write(data if isinstance(data, bytes) else data.encode("utf-8"))

    def test_incremental_lifecycle_reports_ask_pause_update_stop(self):
        log = self.case / "run.log"
        log.write_text("Starting time loop\nTime = 1.0\n"
                       "Solving for p, Initial residual = 0.5, Final residual = 1e-4, No Iterations = 2\n",
                       encoding="utf-8")
        n0 = log.stat().st_size
        d = self.start_mon("m-life", log)
        self.assertEqual(d["monitor_id"], "m-life")
        self.assertTrue(d["alive"])
        self.assertIn(d["status"], ("running", "finished"))
        self.wait_for(lambda: self.state_of("m-life")["checks"] >= 1)
        st = self.state_of("m-life")
        self.assertEqual(st["lines_read_total"], 3)
        self.assertEqual(st["files"][str(log.resolve())]["offset"], n0)
        self.assertEqual(st["files"][str(log.resolve())]["last_read_range"][0], 0)
        self.assertEqual(st["files"][str(log.resolve())]["last_read_range"][1], n0)
        # initial report exists and no model requests were made
        r, rep = self.mon("report", "m-life", "--json")
        self.assertEqual(r.returncode, 0, rep)
        self.assertGreaterEqual(rep["report_seq"], 1)
        self.assertIn(rep["severity"], ("normal", "unknown"))
        self.assertEqual(rep["simulation"]["physical_time"], 1.0)
        self.assertFalse(rep["intervention_performed"])
        self.assertFalse(self.fake_log.exists() and self.fake_entries())
        # incremental append must not reread from offset 0
        self.append_bytes(log, "Time = 2.0\n"
                              "Solving for p, Initial residual = 0.2, Final residual = 1e-6, No Iterations = 1\n")
        n1 = log.stat().st_size
        self.wait_for(lambda: self.state_of("m-life")["physical_time"] == 2.0
                      and self.state_of("m-life")["lines_read_total"] == 5)
        st2 = self.state_of("m-life")
        ranges = st2["files"][str(log.resolve())]["read_ranges"]
        self.assertGreaterEqual(len(ranges), 2)
        self.assertEqual(ranges[0][0], 0)
        self.assertEqual(ranges[1][0], n0)
        self.assertEqual(st2["files"][str(log.resolve())]["offset"], n1)
        r, full = self.mon("report", "m-life", "--full", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertIn("residual.p.initial", full["metrics"])
        self.assertEqual(full["metrics"]["residual.p.initial"]["max"], 0.5)
        self.assertEqual(full["metrics"]["residual.p.initial"]["min"], 0.2)
        self.assertEqual(full["metrics"]["residual.p.initial"]["trend"], "decreasing")
        # outbox cursor read and active anomaly reception with long-poll
        r, out = self.mon("report", "m-life", "--since-seq", "0", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertGreaterEqual(len(out["entries"]), 1)
        cur = out["latest_seq"]
        self.append_bytes(log, "FOAM FATAL ERROR: simulated anomaly\n")
        t0 = time.time()
        r, waitout = self.mon("report", "m-life", "--since-seq", str(cur),
                              "--wait", "3", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertLess(time.time() - t0, 2.8)
        self.assertTrue(waitout["entries"], "daemon did not actively produce report/outbox entry")
        self.assertTrue(any(e.get("severity") == "critical" for e in waitout["entries"]))
        self.assertEqual(waitout["entries"][0]["type"], "anomaly_report")
        # ask while running, then keep monitoring
        r, ans = self.mon("ask", "m-life", "latest status", "--wait", "2", "--json")
        self.assertEqual(r.returncode, 0, ans)
        self.assertTrue(ans["reply_text"])
        self.assertIn("critical", ans["reply_text"])
        self.assertEqual(ans["model_result"], None)  # model analysis disabled by default
        checks_before = self.state_of("m-life")["checks"]
        self.append_bytes(log, "Time = 3.0\n")
        self.wait_for(lambda: self.state_of("m-life")["physical_time"] == 3.0
                      and self.state_of("m-life")["checks"] > checks_before)
        # pause stops reading while daemon stays alive; ask still replies; resume catches up
        r, pz = self.mon("pause", "m-life", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(pz["status"], "paused")
        self.assertTrue(pz["paused"])
        lines_paused = self.state_of("m-life")["lines_read_total"]
        self.append_bytes(log, "Time = 4.0\n")
        time.sleep(0.25)
        stp = self.state_of("m-life")
        self.assertEqual(stp["physical_time"], 3.0)
        self.assertEqual(stp["lines_read_total"], lines_paused)
        r, pa = self.mon("ask", "m-life", "status while paused", "--wait", "2", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertIn("paused=True", pa["reply_text"])
        r, rs = self.mon("resume", "m-life", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(rs["status"], "running")
        self.wait_for(lambda: self.state_of("m-life")["physical_time"] == 4.0)
        r, fullp = self.mon("report", "m-life", "--full", "--json")
        gapkinds = [g["kind"] for g in fullp["coverage"]["gaps"]]
        self.assertIn("paused", gapkinds)
        self.assertIn("resumed", gapkinds)
        # update interval and add a second log; daemon applies update live
        log2 = self.case / "run2.log"
        log2.write_text("Time = 10.0\n", encoding="utf-8")
        r, up = self.mon("update", "m-life", "--report-interval-s", "0.5",
                         "--add-log", str(log2), "--json")
        self.assertEqual(r.returncode, 0, up)
        self.assertIn("report_interval_s", up["changed"])
        self.assertIn("logs", up["changed"])
        self.wait_for(lambda: str(log2.resolve()) in self.state_of("m-life")["files"]
                      and self.state_of("m-life")["files"][str(log2.resolve())]["lines_read"] >= 1)
        self.append_bytes(log2, "Time = 11.0\n")
        self.wait_for(lambda: self.state_of("m-life")["files"][str(log2.resolve())]["line"] >= 2)
        # stop: graceful final report, no simulation signal, no model requests
        r, stopd = self.mon("stop", "m-life", "--wait", "5", "--json")
        self.assertEqual(r.returncode, 0, stopd)
        self.assertEqual(stopd["status"], "stopped")
        self.assertEqual(stopd["final_reason"], "stop_requested")
        r, fin = self.mon("report", "m-life", "--full", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(fin["kind"], "final")
        self.assertFalse(fin["intervention_performed"])
        self.assertFalse(self.fake_log.exists() and self.fake_entries())
        r, ls = self.mon("list", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(ls["count"], 1)
        self.assertEqual(ls["monitors"][0]["status"], "stopped")

    def test_scientific_quality_presets_evidence_and_layer_detail(self):
        rules = self.case / "rules.json"
        rules.write_text(json.dumps({
            "metrics": [
                {"name": "energy_imbalance", "pattern": r"energy imbalance\s*=\s*(?P<value>\S+)",
                 "unit": "1", "min": -0.001, "max": 0.001, "severity": "abnormal"},
                {"name": "wall_heat_flux", "pattern": r"wall heat flux\s*=\s*(?P<value>\S+)",
                 "unit": "W/m^2", "min": -1e9, "max": -1, "severity": "abnormal"},
                {"name": "interface_temp", "pattern": r"interface T\s*=\s*(?P<value>\S+)",
                 "unit": "K"},
                {"name": "coupling_error", "pattern": r"coupling error\s*=\s*(?P<value>\S+)",
                 "unit": "1", "max": 0.001, "severity": "abnormal"},
                {"name": "locality_temp_max", "pattern": r"^max\(T\)\s*=\s*(?P<value>\S+)",
                 "unit": "K", "max": 400, "severity": "abnormal"},
            ],
            "phases": [{"name": "coupled_loop", "pattern": r"coupling phase started"}],
        }), encoding="utf-8")
        log = self.case / "quality.log"
        base_lines = [
            "Starting time loop",
            "Time = 1.0",
            "Solving for p, Initial residual = 0.5, Final residual = 1e-4, No Iterations = 2",
            "energy imbalance = 0.0",
            "wall heat flux = -100",
            "interface T = 330",
            "coupling error = 1e-4",
            "min/max(T) = 300 350",
            "max(T) = 350",
        ]
        log.write_text("\n".join(base_lines) + "\n", encoding="utf-8")
        self.start_mon("m-sci", log, "--rules", str(rules))
        self.wait_for(lambda: self.state_of("m-sci")["checks"] >= 1)
        st = self.state_of("m-sci")
        self.assertEqual(st["severity"], "normal")
        self.assertEqual(st["data_status"], "ok")
        # append a compound scenario with preset truth:
        # - residuals keep decreasing, but energy conservation violates
        # - wall heat flux sign is wrong relative to the explicit rule
        # - intermediate NaN on interface temperature later recovers
        # - one coupling round violates its rule then recovers
        # - a local max(T) excursion beyond the explicit rule, later recovers
        # - an uncommon warning line and a bounding line
        extra = [
            "coupling phase started",
            "Time = 2.0",
            "Solving for p, Initial residual = 0.1, Final residual = 1e-6, No Iterations = 1",
            "energy imbalance = 0.05",
            "wall heat flux = 25",
            "interface T = nan",
            "coupling error = 0.01",
            "max(T) = 460",
            "FOAM Warning: unusual pressure oscillation detected on patch wall",
            "Time = 2.1",
            "interface T = 332",
            "energy imbalance = 0.0001",
            "coupling error = 5e-4",
            "max(T) = 310",
        ]
        offset_before = log.stat().st_size
        self.append_bytes(log, "\n".join(extra) + "\n")
        total_lines = len(base_lines) + len(extra)
        self.wait_for(lambda: self.state_of("m-sci")["lines_read_total"] == total_lines
                      and self.state_of("m-sci")["checks"] >= 2, timeout=8)
        r, full = self.mon("report", "m-sci", "--full", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(full["severity"], "critical")  # historical NaN stays visible
        self.assertEqual(full["simulation"]["status"], "running")
        self.assertEqual(full["simulation"]["phase"], "coupled_loop")
        self.assertEqual(full["simulation"]["physical_time"], 2.1)
        anoms = full["anomalies"]
        by_kind = {}
        for a in anoms:
            by_kind.setdefault(a["kind"], []).append(a)
        # residuals decreased but were not used to call the simulation healthy
        res = full["numerical_stability"]["residual_observations"]["residual.p.initial"]
        self.assertEqual(res["last"], 0.1)
        self.assertEqual(res["min"], 0.1)
        self.assertEqual(res["max"], 0.5)
        self.assertIn("residual decreases alone do not establish", full["numerical_stability"]["caveat"])
        # energy conservation rule: first violation recovered, evidence line/value/unit
        energy = [a for a in anoms if a.get("metric") == "energy_imbalance"][0]
        self.assertEqual(energy["kind"], "rule_violation")
        self.assertTrue(energy["recovered"])
        self.assertEqual(energy["first_line"], 13)
        self.assertEqual(energy["last_value"], 0.05)
        self.assertEqual(energy["unit"], "1")
        self.assertAlmostEqual(energy["recovered_value"], 0.0001)
        # wall heat flux sign error (rule max=-1) remains open
        flux = [a for a in anoms if a.get("metric") == "wall_heat_flux"][0]
        self.assertFalse(flux["recovered"])
        self.assertEqual(flux["last_value"], 25.0)
        self.assertEqual(flux["unit"], "W/m^2")
        self.assertEqual(flux["first_line"], 14)
        self.assertIn("wall heat flux = 25", flux["snippet"])
        # intermediate NaN retained as recovered historical critical anomaly
        nf = [a for a in anoms if a["kind"] == "non_finite"][0]
        self.assertEqual(nf["metric"], "interface_temp")
        self.assertEqual(nf["severity"], "critical")
        self.assertTrue(nf["recovered"])
        self.assertEqual(nf["first_line"], 15)
        self.assertAlmostEqual(nf["recovered_value"], 332.0)
        # coupling round anomaly recovered
        ce = [a for a in anoms if a.get("metric") == "coupling_error"][0]
        self.assertTrue(ce["recovered"])
        self.assertEqual(ce["first_line"], 16)
        # local extremum beyond rule recovered, and min/max metrics kept extremes
        lm = [a for a in anoms if a.get("metric") == "locality_temp_max"][0]
        self.assertTrue(lm["recovered"])
        self.assertEqual(lm["last_value"], 460.0)
        self.assertEqual(full["metrics"]["max_T"]["max"], 460.0)
        self.assertEqual(full["metrics"]["max_T"]["last"], 310.0)
        self.assertEqual(full["metrics"]["max_T"]["min"], 310.0)
        # uncommon warning recorded (and not hidden)
        self.assertTrue(any(a["kind"] in ("warning", "bounding_clipping") for a in anoms))
        # preset truth: six distinct anomalies, all retained; no anomaly lost
        self.assertGreaterEqual(len(anoms), 6)
        # evidence line/offset index must point at the exact physical line
        raw = log.read_bytes()
        ev = [e for e in full["evidence_index"] if e["kind"] == "rule_violation"
              and e["metric"] == "wall_heat_flux"][0]
        self.assertEqual(ev["source"], str(log.resolve()))
        self.assertEqual(ev["line"], 14)
        self.assertTrue(raw[ev["offset"]:].startswith(b"wall heat flux = 25"))
        # intermediate/full report layering
        r, brief = self.mon("report", "m-sci", "--json")
        self.assertNotIn("anomalies_full", brief)
        self.assertEqual(len(brief["anomalies"]), len(anoms))
        self.assertTrue(all(a["status"] in ("open", "recovered") for a in brief["anomalies"]))
        self.assertIn("anomalies_full", full)
        self.assertFalse(full["intervention_performed"])
        self.assertTrue(full["limitations"])
        # ask matched evidence by metric name
        r, ans = self.mon("ask", "m-sci", "what happened to wall_heat_flux energy_imbalance",
                          "--wait", "2", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertTrue(any(a["metric"] == "wall_heat_flux" for a in ans["matched_anomalies"]))
        self.assertTrue(ans["evidence_index"])
        self.assertIn("line", ans["evidence_index"][0])
        r, ans2 = self.mon("ask", "m-sci", "never_observed_quantity", "--wait", "2", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertIn("没有匹配到直接异常证据", ans2["reply_text"])
        r, stopd = self.mon("stop", "m-sci", "--wait", "5", "--json")
        self.assertEqual(r.returncode, 0, stopd)
        # missing configured key metric -> unknown, listed as unavailable (never fabricated)
        log2 = self.case / "missing_metric.log"
        log2.write_text("Time = 1.0\nSolving for p, Initial residual = 0.1, Final residual = 1e-3, No Iterations = 1\n",
                        encoding="utf-8")
        rules2 = self.case / "rules2.json"
        rules2.write_text(json.dumps({"metrics": [
            {"name": "never_seen_metric", "pattern": r"never_seen\s*=\s*(?P<value>\S+)",
             "unit": "K", "min": 0}]}), encoding="utf-8")
        self.start_mon("m-missing-metric", log2, "--rules", str(rules2))
        self.wait_for(lambda: self.state_of("m-missing-metric")["checks"] >= 1)
        self.wait_for(lambda: self.state_of("m-missing-metric")["severity"] == "unknown")
        r, repm = self.mon("report", "m-missing-metric", "--full", "--json")
        self.assertEqual(repm["severity"], "unknown")
        self.assertIn("never_seen_metric", repm["coupling"]["unavailable_rule_metrics"])
        self.assertTrue(any("never_seen_metric" in u for u in repm["unknowns"]))
        self.mon("stop", "m-missing-metric", "--wait", "5", "--json")

    def test_monitor_rotation_truncation_rollback_partial_and_fatal_continue(self):
        log = self.case / "rot.log"
        log.write_text("Time = 5.0\nSolving for U, Initial residual = 0.2, Final residual = 1e-3, No Iterations = 1\n",
                       encoding="utf-8")
        self.start_mon("m-rot", log, interval="0.06")
        self.wait_for(lambda: self.state_of("m-rot")["checks"] >= 1)
        # partial line split across writes
        self.append_bytes(log, b"Time = 6.\n")
        # time rollback within same file
        self.append_bytes(log, "Time = 4.0\n")
        self.wait_for(lambda: self.state_of("m-rot")["time_rollbacks"] >= 1)
        st = self.state_of("m-rot")
        self.assertIn("time_rollback", [a["kind"] for a in st["anomalies"]])
        self.assertTrue(any(r.get("reason") == "time_rollback" for r in st.get("run_segments", [])))
        # rotation via rename (distinct inode kept alive)
        os.rename(log, self.case / "rot.log.1")
        log.write_text("Time = 0.1\nSolving for U, Initial residual = 0.3, Final residual = 1e-3, No Iterations = 1\n",
                       encoding="utf-8")
        self.wait_for(lambda: self.state_of("m-rot")["files"][str(log.resolve())]["generation"] >= 1)
        st = self.state_of("m-rot")
        self.assertIn("log_rotation", [a["kind"] for a in st["anomalies"]])
        rollbacks_after_rotation = st["time_rollbacks"]
        self.assertEqual(rollbacks_after_rotation, 1)  # new generation Time=0.1 is not a rollback
        # truncation of the same inode
        with open(log, "r+", encoding="utf-8") as fh:
            fh.truncate(0)
            fh.seek(0)
            fh.write("Time = 1.0\n")
        self.wait_for(lambda: self.state_of("m-rot")["files"][str(log.resolve())]["generation"] >= 2)
        st = self.state_of("m-rot")
        self.assertIn("log_truncation", [a["kind"] for a in st["anomalies"]])
        # partial line completion after truncation
        self.append_bytes(log, "Solving for U, Initial residual = 0.1, Final residual = 1e-4")
        time.sleep(0.2)
        self.append_bytes(log, ", No Iterations = 2\n")
        self.wait_for(lambda: ("residual.U.initial" in self.state_of("m-rot")["metrics"]
                               and self.state_of("m-rot")["files"][str(log.resolve())]["line"] >= 2))
        # fatal marker default continues monitoring so later evidence is not lost
        self.append_bytes(log, "FOAM FATAL ERROR: intermediate\n")
        self.wait_for(lambda: any(a["kind"] == "fatal_error"
                                  for a in self.state_of("m-rot")["anomalies"]))
        checks_f = self.state_of("m-rot")["checks"]
        self.append_bytes(log, "Time = 2.0\n")
        self.wait_for(lambda: self.state_of("m-rot")["physical_time"] == 2.0
                      and self.state_of("m-rot")["checks"] > checks_f)
        r, full = self.mon("report", "m-rot", "--full", "--json")
        gapk = [g["kind"] for g in full["coverage"]["gaps"]]
        self.assertIn("log_rotated", gapk)
        self.assertIn("log_truncated", gapk)
        self.assertIn("time_rollback", gapk)
        self.assertTrue(full["simulation"]["time_rollbacks"] == 1)
        self.assertEqual(full["simulation"]["status"], "running")
        self.mon("stop", "m-rot", "--wait", "5", "--json")

    def test_crash_recovery_duplicate_start_and_independent_daemon(self):
        log = self.case / "rec.log"
        log.write_text("Time = 1.0\nSolving for p, Initial residual = 0.4, Final residual = 1e-4, No Iterations = 1\n",
                       encoding="utf-8")
        self.start_mon("m-rec", log, interval="0.06", report_interval="0.15")
        self.wait_for(lambda: self.state_of("m-rec")["checks"] >= 2)
        # duplicate start must be rejected without spawning another daemon
        st_before = self.state_of("m-rec")
        r, dup = self.mon("start", "--id", "m-rec", "--cwd", str(self.case),
                          "--log", str(log), "--interval-s", "0.06")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(dup["error_code"], "MONITOR_EXISTS")
        self.assertEqual(self.state_of("m-rec")["daemon_pid"], st_before["daemon_pid"])
        # no commands issued: daemon actively schedules periodic reports in background
        self.wait_for(lambda: self.state_of("m-rec")["report_seq"] >= 2, timeout=4)
        r, out = self.mon("report", "m-rec", "--since-seq", "1", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertTrue(any(e.get("kind") in ("scheduled", "initial", "anomaly")
                            for e in out["entries"]))
        # simulate host/daemon abrupt kill
        st = self.state_of("m-rec")
        pid = st["daemon_pid"]
        lines_before = st["lines_read_total"]
        os.kill(pid, signal.SIGKILL)
        time.sleep(0.15)
        r, s1 = self.mon("status", "m-rec", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(s1["status"], "interrupted")
        self.assertFalse(s1["alive"])
        self.assertTrue(s1["recoverable"])
        # append while down; recovery must continue from saved offsets without duplicates
        self.append_bytes(log, "Time = 2.0\nSolving for p, Initial residual = 0.3, Final residual = 1e-4, No Iterations = 1\n")
        lines_total = 4
        r, rec = self.mon("recover", "m-rec", "--json")
        self.assertEqual(r.returncode, 0, rec)
        self.assertEqual(rec["results"][0]["action"], "recovered")
        self.wait_for(lambda: self.state_of("m-rec")["lines_read_total"] == lines_total
                      and self.state_of("m-rec")["physical_time"] == 2.0)
        st2 = self.state_of("m-rec")
        self.assertEqual(st2["lines_read_total"], lines_total)
        self.assertEqual(st2["recovered_count"], 1)
        self.assertTrue(any(g["kind"] == "monitor_interrupted" for g in st2["gaps"]))
        r, out2 = self.mon("report", "m-rec", "--since-seq", "0", "--json")
        self.assertTrue(any(e.get("kind") == "recovery" for e in out2["entries"]))
        # ask still works after recovery and monitoring keeps advancing
        r, ans = self.mon("ask", "m-rec", "status", "--wait", "2", "--json")
        self.assertEqual(r.returncode, 0, ans)
        self.append_bytes(log, "Time = 3.0\n")
        self.wait_for(lambda: self.state_of("m-rec")["physical_time"] == 3.0)
        # stop releases process and lock; no leftover daemon
        r, stopd = self.mon("stop", "m-rec", "--wait", "5", "--json")
        self.assertEqual(r.returncode, 0, stopd)
        self.assertEqual(stopd["status"], "stopped")
        time.sleep(0.1)
        self.assertFalse((self.state / "monitors" / "m-rec" / "daemon.lock").exists() and
                         json.loads((self.state / "monitors" / "m-rec" / "state.json").read_text())["daemon_pid"])

    def test_validation_security_normal_end_pid_isolation_and_stale_stop(self):
        log = self.case / "v.log"
        log.write_text("Time = 1.0\n", encoding="utf-8")
        # argument and path validation (no state/daemon created)
        cases = [
            (["start", "--id", "bad1", "--cwd", str(self.case)], "INVALID_ARGS"),
            (["start", "--id", "bad2", "--cwd", str(self.case), "--log", str(self.outside / "x.log")], "CWD_NOT_ALLOWED"),
            (["start", "--id", "bad3", "--cwd", str(self.case), "--log",
              str(self.home / ".ssh" / "log")], "CWD_NOT_ALLOWED"),
            (["start", "--id", "bad4", "--cwd", str(self.case), "--log", str(log),
              "--interval-s", "0"], "INVALID_ARGS"),
            (["start", "--id", "bad5", "--cwd", str(self.case), "--log", str(log),
              "--interval-s", "nan"], "INVALID_ARGS"),
            (["start", "--id", "bad6", "--cwd", str(self.case), "--log", str(log),
              "--rules", str(self.outside / "rules.json")], "CWD_NOT_ALLOWED"),
        ]
        for args, code in cases:
            with self.subTest(args=args[:2]):
                r, d = self.mon(*args)
                self.assertEqual(r.returncode, 2, d)
                self.assertEqual(d["error_code"], code)
        bad_rules = self.case / "badrules.json"
        bad_rules.write_text('{"metrics": [{"name": "x", "pattern": "("}]}', encoding="utf-8")
        r, d = self.mon("start", "--id", "bad7", "--cwd", str(self.case), "--log", str(log),
                        "--rules", str(bad_rules))
        self.assertEqual(r.returncode, 2)
        self.assertEqual(d["error_code"], "INVALID_CONFIG")
        r, d = self.mon("status", "does-not-exist")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(d["error_code"], "MONITOR_NOT_FOUND")
        r, d = self.mon("list")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(d["count"], 0)
        # stop must never signal the simulation pid
        sim = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(lambda: (sim.poll() is None and sim.kill(), sim.wait()))
        self.start_mon("m-pid", log, "--pid", str(sim.pid))
        self.wait_for(lambda: self.state_of("m-pid")["checks"] >= 1)
        r, stopd = self.mon("stop", "m-pid", "--wait", "5", "--json")
        self.assertEqual(r.returncode, 0, stopd)
        self.assertIsNone(sim.poll(), "monitor stop must not kill the monitored simulation")
        for pth in [self.state / "monitors"] + list((self.state / "monitors").rglob("*")):
            if pth.name.startswith(".start-"):
                continue
            mode = stat.S_IMODE(pth.lstat().st_mode)
            if pth.is_dir():
                self.assertEqual(mode, 0o700, f"monitor dir mode {pth}")
            elif pth.is_file():
                self.assertEqual(mode, 0o600, f"monitor file mode {pth}")
        # log path swapped to a symlink is refused; sensitive target content never read;
        # update triggers an immediate re-check even with a long interval
        log_l = self.case / "link.log"
        log_l.write_text("Time = 1.0\nSolving for p, Initial residual = 0.3, Final residual = 1e-4, No Iterations = 1\n",
                         encoding="utf-8")
        secret = self.outside / "secret_log.txt"
        secret.write_text("SECRET_LOG_CONTENT_DO_NOT_REPRODUCE\n", encoding="utf-8")
        self.start_mon("m-link", log_l, interval="30", report_interval="60")
        self.wait_for(lambda: self.state_of("m-link")["checks"] >= 1)
        self.append_bytes(log_l, "Time = 2.0\n")
        r, up2 = self.mon("update", "m-link", "--max-checks", "50", "--json")
        self.assertEqual(r.returncode, 0, up2)
        self.wait_for(lambda: self.state_of("m-link")["physical_time"] == 2.0, timeout=3)
        lines_before = self.state_of("m-link")["lines_read_total"]
        r, up3 = self.mon("update", "m-link", "--interval-s", "0.1", "--json")
        self.assertEqual(r.returncode, 0, up3)
        log_l.unlink()
        os.symlink(str(secret), str(log_l))
        self.wait_for(lambda: any(g["kind"] == "log_symlink_refused"
                                  for g in self.state_of("m-link")["gaps"]))
        time.sleep(0.2)
        stl = self.state_of("m-link")
        self.assertEqual(stl["lines_read_total"], lines_before)
        self.assertNotIn("SECRET_LOG_CONTENT", (self.state / "monitors" / "m-link" / "state.json").read_text())
        self.assertNotIn("SECRET_LOG_CONTENT", (self.state / "monitors" / "m-link" / "events.jsonl").read_text())
        self.mon("stop", "m-link", "--wait", "5", "--json")
        # normal end marker -> automatic final report, daemon exits, cannot resume/ask
        log_end = self.case / "end.log"
        log_end.write_text("Time = 1.0\nSolving for p, Initial residual = 0.1, Final residual = 1e-4, No Iterations = 1\nEnd\n",
                           encoding="utf-8")
        self.start_mon("m-end", log_end, report_interval="20")
        self.wait_for(lambda: self.state_of("m-end")["status"] == "finished", timeout=5)
        st = self.state_of("m-end")
        self.assertEqual(st["final_reason"], "normal_end")
        self.assertIsNone(st["daemon_pid"])
        r, rep = self.mon("report", "m-end", "--full", "--json")
        self.assertEqual(rep["kind"], "final")
        self.assertIn("final_report", [e["type"] for e in self.mon("report", "m-end", "--since-seq", "0", "--json")[1]["entries"]])
        r, ask = self.mon("ask", "m-end", "status", "--wait", "1")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(ask["error_code"], "MONITOR_BUSY")
        r, rs = self.mon("resume", "m-end")
        self.assertEqual(r.returncode, 2)
        # abnormal pid exit ends monitor with failed final report
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.25)"])
        log_ab = self.case / "ab.log"
        log_ab.write_text("Time = 1.0\n", encoding="utf-8")
        self.start_mon("m-ab", log_ab, "--pid", str(p.pid))
        p.wait()
        self.wait_for(lambda: self.state_of("m-ab")["status"] == "failed", timeout=5)
        self.assertEqual(self.state_of("m-ab")["final_reason"], "abnormal_exit")
        self.assertIn("process_exit", [a["kind"] for a in self.state_of("m-ab")["anomalies"]])
        # stale stop after daemon kill writes final report safely
        log_st = self.case / "stale.log"
        log_st.write_text("Time = 1.0\n", encoding="utf-8")
        self.start_mon("m-stale", log_st)
        self.wait_for(lambda: self.state_of("m-stale")["checks"] >= 1)
        os.kill(self.state_of("m-stale")["daemon_pid"], signal.SIGKILL)
        time.sleep(0.12)
        r, stopd = self.mon("stop", "m-stale", "--wait", "5", "--json")
        self.assertEqual(r.returncode, 0, stopd)
        self.assertEqual(stopd["status"], "stopped")
        self.assertEqual(self.state_of("m-stale")["final_reason"],
                         "stopped_while_daemon_not_running")

    def test_parallel_monitors_alert_dedup_and_model_analysis_optional(self):
        log1 = self.case / "p1.log"
        log2 = self.case / "p2.log"
        log1.write_text("Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                        encoding="utf-8")
        log2.write_text("Time = 1.0\nSolving for p, Initial residual = 0.3, Final residual = 1e-4, No Iterations = 1\n", encoding="utf-8")
        self.start_mon("m-p1", log1, interval="0.06", report_interval="20")
        self.start_mon("m-p2", log2, interval="0.06", report_interval="20")
        self.wait_for(lambda: self.state_of("m-p1")["checks"] >= 1
                      and self.state_of("m-p2")["checks"] >= 1)
        # repeated identical nonfinite line aggregates count without duplicate anomaly IDs/alerts
        self.append_bytes(log1, "min/max(T) = nan nan\n")
        self.wait_for(lambda: len(self.state_of("m-p1")["anomalies"]) >= 2)
        st_a = self.state_of("m-p1")
        ids1 = [a["id"] for a in st_a["anomalies"]]
        outbox_path = self.state / "monitors" / "m-p1" / "outbox.jsonl"
        reports_before = len([x for x in outbox_path.read_text().splitlines()
                              if x.strip() and json.loads(x).get("type") == "anomaly_report"])
        self.append_bytes(log1, "min/max(T) = inf inf\n")
        self.wait_for(lambda: any(a.get("metric") == "min_T" and a.get("count", 0) >= 2
                                  for a in self.state_of("m-p1")["anomalies"]))
        st_b = self.state_of("m-p1")
        self.assertEqual([a["id"] for a in st_b["anomalies"]], ids1)
        reports_after = len([x for x in outbox_path.read_text().splitlines()
                             if x.strip() and json.loads(x).get("type") == "anomaly_report"])
        self.assertEqual(reports_after, reports_before, "repeated occurrence must not re-alert")
        self.assertEqual(self.state_of("m-p2")["severity"], "normal")
        self.assertEqual(self.state_of("m-p2")["anomalies"], [])
        r, ls = self.mon("list", "--json")
        self.assertEqual(ls["count"], 2)
        self.assertEqual({m["monitor_id"] for m in ls["monitors"]}, {"m-p1", "m-p2"})
        self.mon("stop", "m-p1", "--wait", "5", "--json")
        self.mon("stop", "m-p2", "--wait", "5", "--json")
        # model analysis is opt-in and enforced by max request budget; fake CLI only
        self.assertFalse(self.fake_log.exists() and self.fake_entries())
        log3 = self.case / "model.log"
        log3.write_text("Time = 1.0\nSolving for p, Initial residual = 0.1, Final residual = 1e-4, No Iterations = 1\n",
                        encoding="utf-8")
        self.start_mon("m-model", log3, "--model-analysis", "--max-model-requests", "1",
                       "--model-timeout-s", "5", interval="0.1", report_interval="0.2")
        self.wait_for(lambda: self.state_of("m-model")["model_requests"] == 1
                      and self.state_of("m-model")["report_seq"] >= 2, timeout=8)
        stm = self.state_of("m-model")
        self.assertEqual(stm["model_requests"], 1)
        self.assertEqual(stm["model_errors"], 0)
        self.assertTrue(self.fake_entries(), "optional model analysis should call configured fake CLI")
        r, ans = self.mon("ask", "m-model", "status", "--wait", "2", "--analyze", "--json")
        self.assertEqual(r.returncode, 0, ans)
        self.assertFalse(ans["model_result"]["ok"])
        self.assertEqual(ans["model_result"]["skipped"], "max_model_requests_reached")
        checks_m = self.state_of("m-model")["checks"]
        self.append_bytes(log3, "Time = 2.0\n")
        self.wait_for(lambda: self.state_of("m-model")["physical_time"] == 2.0
                      and self.state_of("m-model")["checks"] > checks_m)
        r, repm = self.mon("report", "m-model", "--full", "--json")
        self.assertEqual(repm["model"]["model_requests"], 1)
        self.assertIn("no savings percentage is claimed", repm["model"]["savings_statement"])
        self.assertNotIn("%", repm["model"]["savings_statement"].replace("percentage", ""))
        self.mon("stop", "m-model", "--wait", "5", "--json")


    def test_model_analysis_ask_and_failure_isolated_from_monitoring(self):
        log = self.case / "mq.log"
        log.write_text("Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                       encoding="utf-8")
        self.start_mon("m-ask-model", log, "--model-analysis", "--max-model-requests", "2",
                       "--model-timeout-s", "5", interval="0.1", report_interval="20")
        self.wait_for(lambda: self.state_of("m-ask-model")["checks"] >= 1)
        self.assertFalse(self.fake_log.exists() and self.fake_entries())
        r, ans = self.mon("ask", "m-ask-model", "what is the status?", "--analyze",
                          "--wait", "4", "--json")
        self.assertEqual(r.returncode, 0, ans)
        self.assertIsNotNone(ans["model_result"])
        self.assertTrue(ans["model_result"]["ok"])
        self.assertEqual(ans["model_result"]["purpose"], "ask")
        self.assertIn("模型分析结果", ans["reply_text"])
        self.assertEqual(self.state_of("m-ask-model")["model_requests"], 1)
        self.assertTrue(self.fake_entries())
        checks = self.state_of("m-ask-model")["checks"]
        self.append_bytes(log, "Time = 2.0\n")
        self.wait_for(lambda: self.state_of("m-ask-model")["physical_time"] == 2.0
                      and self.state_of("m-ask-model")["checks"] > checks)
        self.mon("stop", "m-ask-model", "--wait", "5", "--json")
        # model failure (unavailable binary) is recorded separately and never stops monitoring
        badcfg = self.home / "bad_binary_config.toml"
        badcfg.write_text(
            f'allowed_roots = ["{self.root}"]\nbinary = "{self.home / "missing-claude"}"\n',
            encoding="utf-8")
        log2 = self.case / "mf.log"
        log2.write_text("Time = 1.0\nSolving for p, Initial residual = 0.3, Final residual = 1e-4, No Iterations = 1\n", encoding="utf-8")
        env = {"CLAUDE_WORKER_CONFIG": str(badcfg)}
        r = self.run_cw(["monitor", "start", "--id", "m-model-fail", "--cwd", str(self.case),
                         "--log", str(log2), "--interval-s", "0.1",
                         "--report-interval-s", "0.2", "--control-poll-s", "0.03",
                         "--duration-s", "20", "--model-analysis",
                         "--max-model-requests", "2", "--model-timeout-s", "2",
                         "--json"], env_extra=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = json.loads(r.stdout)
        self._monitor_cleanup.append((self.state, "m-model-fail"))
        self.wait_for(lambda: self.state_of("m-model-fail")["model_requests"] >= 1
                      and self.state_of("m-model-fail")["model_errors"] >= 1, timeout=8)
        stm = self.state_of("m-model-fail")
        self.assertEqual(stm["status"], "running")
        self.assertEqual(stm["severity"], "normal")  # monitor failure is not simulation failure
        checks = stm["checks"]
        self.append_bytes(log2, "Time = 2.0\n")
        self.wait_for(lambda: self.state_of("m-model-fail")["physical_time"] == 2.0
                      and self.state_of("m-model-fail")["checks"] > checks)
        r2 = self.run_cw(["monitor", "stop", "m-model-fail", "--wait", "5", "--json"],
                         env_extra=env)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        # model timeout: wrapper timeout kills the slow fake child, monitor continues
        slow = self.case / "slow_claude.py"
        slow.write_text("#!/usr/bin/env python3\nimport time\ntime.sleep(30)\n", encoding="utf-8")
        os.chmod(slow, 0o755)
        slowcfg = self.home / "slow_binary_config.toml"
        slowcfg.write_text(
            f'allowed_roots = ["{self.root}"]\nbinary = "{slow}"\n', encoding="utf-8")
        log3 = self.case / "mt.log"
        log3.write_text("Time = 1.0\nSolving for p, Initial residual = 0.3, Final residual = 1e-4, No Iterations = 1\n",
                        encoding="utf-8")
        env3 = {"CLAUDE_WORKER_CONFIG": str(slowcfg)}
        r3 = self.run_cw(["monitor", "start", "--id", "m-model-timeout", "--cwd", str(self.case),
                          "--log", str(log3), "--interval-s", "0.1",
                          "--report-interval-s", "0.2", "--control-poll-s", "0.03",
                          "--duration-s", "20", "--model-analysis",
                          "--max-model-requests", "1", "--model-timeout-s", "0.4",
                          "--json"], env_extra=env3, timeout=30)
        self.assertEqual(r3.returncode, 0, r3.stdout + r3.stderr)
        self._monitor_cleanup.append((self.state, "m-model-timeout"))
        self.wait_for(lambda: self.state_of("m-model-timeout")["model_requests"] >= 1
                      and self.state_of("m-model-timeout")["model_errors"] >= 1, timeout=8)
        stt = self.state_of("m-model-timeout")
        self.assertEqual(stt["status"], "running")
        self.assertEqual(stt["severity"], "normal")
        checks_t = stt["checks"]
        self.append_bytes(log3, "Time = 2.0\n")
        self.wait_for(lambda: self.state_of("m-model-timeout")["physical_time"] == 2.0
                      and self.state_of("m-model-timeout")["checks"] > checks_t)
        r4 = self.run_cw(["monitor", "stop", "m-model-timeout", "--wait", "5", "--json"],
                         env_extra=env3)
        self.assertEqual(r4.returncode, 0, r4.stdout + r4.stderr)


    def test_combined_faults_keep_critical_and_four_dimensions_separate(self):
        rules = self.case / "combo_rules.json"
        rules.write_text(json.dumps({"version": "combo-1", "metrics": [{
            "name": "energy", "pattern": r"energy\s*=\s*(?P<value>\S+)",
            "unit": "1", "min": -0.01, "max": 0.01, "severity": "abnormal"}]}),
            encoding="utf-8")
        la = self.case / "combo_a.log"
        lb = self.case / "combo_b.log"
        header = "Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"
        la.write_text(header + "energy = 0.001\n", encoding="utf-8")
        lb.write_text(header + "energy = 0.002\n", encoding="utf-8")
        base_cfg = (f'binary = "{FAKE}"\nmax_concurrent = 4\nqueue_timeout_s = 5\n'
                    'total_timeout_s = 10\nstall_timeout_s = 5\n')
        self.cfg_path.write_text(f'allowed_roots = ["{self.root}"]\n' + base_cfg,
                                 encoding="utf-8")
        mid = "m-combo"
        r, d = self.mon("start", "--id", mid, "--cwd", str(self.case),
                        "--log", str(la), "--log", str(lb), "--rules", str(rules),
                        "--interval-s", "0.06", "--report-interval-s", "20",
                        "--control-poll-s", "0.03", "--duration-s", "30")
        self.assertEqual(r.returncode, 0, d)
        self._monitor_cleanup.append((self.state, mid))
        self.wait_for(lambda: self.state_of(mid)["severity"] == "normal"
                      and self.state_of(mid)["rules"].get("status") == "ok")
        # Combined faults while paused: tail fatal, rotated log moved away, rules missing
        self.mon("pause", mid, "--json")
        self.append_bytes(la, "FOAM FATAL ERROR: combined tail\n")
        self.append_bytes(lb, "energy = 0.8\n")
        os.rename(lb, self.outside / "combo_b_moved.log")
        lb.write_text(header, encoding="utf-8")
        rules_moved = self.case / "combo_rules.moved.json"
        rules.rename(rules_moved)
        self.mon("resume", mid, "--json")
        self.wait_for(lambda: any(a["kind"] == "fatal_error"
                                  for a in self.state_of(mid)["anomalies"])
                      and any(g["kind"] == "rotated_tail_unavailable"
                              for g in self.state_of(mid)["gaps"])
                      and any(g["kind"] == "rules_missing"
                              for g in self.state_of(mid)["gaps"]), timeout=8)
        st = self.state_of(mid)
        self.assertEqual(st["severity"], "critical")
        self.assertEqual(st["coverage_credibility"], "incomplete")
        self.assertEqual(st["simulation_status"], "running")
        self.assertEqual(st["status"], "running")
        self.assertTrue(st["rules_observation"]["required"])
        self.assertFalse(st["rules_observation"]["complete"])
        fatal = [a for a in st["anomalies"] if a["kind"] == "fatal_error"][0]
        self.assertEqual(fatal["severity"], "critical")
        r, rep = self.mon("report", mid, "--full", "--json")
        self.assertEqual(rep["severity"], "critical")
        self.assertEqual(rep["coverage"]["credibility"], "incomplete")
        self.assertEqual(rep["simulation"]["status"], "running")
        self.assertTrue(any("rules_unavailable" in u for u in rep["unknowns"]))
        self.assertTrue(any("unrecovered_log_gaps" in u for u in rep["unknowns"]))
        self.assertTrue(any(a["kind"] == "fatal_error" and a["severity"] == "critical"
                            for a in rep["anomalies"]))
        # Revoke authorization while running: reads stop, prior critical evidence stays
        self.atomic_write(self.cfg_path,
                          f'allowed_roots = ["{self.outside}"]\n' + base_cfg)
        self.wait_for(lambda: self.state_of(mid)["authorization"].get("ok") is False,
                      timeout=6)
        lines_frozen = self.state_of(mid)["lines_read_total"]
        self.append_bytes(la, "\nenergy = 0.001\n")
        time.sleep(0.3)
        st2 = self.state_of(mid)
        self.assertEqual(st2["lines_read_total"], lines_frozen)
        self.assertEqual(st2["data_status"], "unauthorized")
        self.assertEqual(st2["severity"], "critical")
        # Restore authorization and rules, append fresh observations in both sources
        self.cfg_path.write_text(f'allowed_roots = ["{self.root}"]\n' + base_cfg,
                                 encoding="utf-8")
        rules_moved.rename(rules)
        self.wait_for(lambda: self.state_of(mid)["authorization"].get("ok") is True,
                      timeout=6)
        self.append_bytes(lb, "energy = 0.002\n")
        self.wait_for(lambda: any(m["rule"] == "energy" for m in
                                  self.state_of(mid)["rules_observation"]["missing_observations"]),
                      timeout=6)
        # New generation B still needs fresh observation until its appended line is read
        self.wait_for(lambda: not self.state_of(mid)["rules_observation"]["missing_observations"],
                      timeout=8)
        st3 = self.state_of(mid)
        self.assertEqual(st3["severity"], "critical")
        self.assertTrue(any(a["kind"] == "fatal_error" for a in st3["anomalies"]))
        self.assertEqual(st3["coverage_credibility"], "incomplete")
        self.mon("stop", mid, "--wait", "5", "--json")

    def test_p0_1_bounded_end_drain_tail_pid_backlog_restart_and_multi_source(self):
        # first 32-byte block ends exactly after End; a later block has FATAL
        first = "p" * 16 + "\n" + "Time = 1.0\nEnd\n"
        self.assertEqual(len(first.encode()), 32)
        log = self.case / "end_first.log"
        log.write_bytes(first.encode() + b"FOAM FATAL ERROR: later block after end\n")
        mid = "m-p01-end-fatal"
        self.start_mon(mid, log, "--max-read-bytes", "32", interval="0.05",
                       report_interval="20")
        self.wait_for(lambda: self.state_of(mid)["status"] in ("failed", "finished"),
                      timeout=6)
        st = self.state_of(mid)
        self.assertEqual(st["status"], "failed")
        self.assertEqual(st["final_reason"], "fatal_after_end")
        self.assertEqual(st["lines_read_total"], 4)
        self.assertFalse(st["end_seen"])
        self.assertIn("content_after_end", [g["kind"] for g in st["gaps"]])
        self.assertIn("fatal_error", [a["kind"] for a in st["anomalies"]])
        self.assertEqual(st["severity"], "critical")
        r, rep = self.mon("report", mid, "--full", "--json")
        self.assertEqual(rep["kind"], "final")
        self.assertNotEqual(rep["severity"], "normal")

        # trailing line without newline after End is flushed and checked
        log2 = self.case / "tail_no_newline.log"
        log2.write_bytes(b"Time = 1.0\nEnd\nFOAM FATAL ERROR: tail without newline")
        mid2 = "m-p01-tail"
        self.start_mon(mid2, log2, interval="0.05", report_interval="20")
        self.wait_for(lambda: self.state_of(mid2)["status"] in ("failed", "finished"),
                      timeout=6)
        st2 = self.state_of(mid2)
        self.assertEqual(st2["status"], "failed")
        self.assertEqual(st2["final_reason"], "fatal_after_end")
        fatal2 = [a for a in st2["anomalies"] if a["kind"] == "fatal_error"][0]
        self.assertTrue(fatal2.get("unterminated_tail"))
        self.assertEqual(fatal2["first_line"], 3)
        gapk2 = [g["kind"] for g in st2["gaps"]]
        self.assertIn("unterminated_tail_processed", gapk2)
        self.assertIn("content_after_end", gapk2)
        self.assertEqual(st2["lines_read_total"], 3)

        # End marker itself at EOF without a newline is recognized via bounded tail flush
        log2b = self.case / "end_no_newline.log"
        log2b.write_bytes(b"Time = 1.0\nEnd")
        mid2b = "m-p01-end-tail"
        self.start_mon(mid2b, log2b, interval="0.05", report_interval="20")
        self.wait_for(lambda: self.state_of(mid2b)["status"] in ("failed", "finished"),
                      timeout=6)
        st2b = self.state_of(mid2b)
        self.assertEqual(st2b["status"], "finished")
        self.assertEqual(st2b["final_reason"], "normal_end")
        self.assertEqual(st2b["lines_read_total"], 2)
        self.assertIn("unterminated_tail_processed",
                      [g["kind"] for g in st2b["gaps"]])

        # End after a post-End FATAL must not turn the final state back to normal
        log2c = self.case / "fatal_then_end.log"
        log2c.write_bytes(b"Time = 1.0\nEnd\nFOAM FATAL ERROR: after end\nEnd\n")
        mid2c = "m-p01-fatal-end"
        self.start_mon(mid2c, log2c, interval="0.05", report_interval="20")
        self.wait_for(lambda: self.state_of(mid2c)["status"] in ("failed", "finished"),
                      timeout=6)
        st2c = self.state_of(mid2c)
        self.assertEqual(st2c["status"], "failed")
        self.assertEqual(st2c["final_reason"], "fatal_after_end")
        self.assertEqual(st2c["severity"], "critical")
        r, rep = self.mon("report", mid2c, "--full", "--json")
        self.assertNotEqual(rep["severity"], "normal")

        # PID already exited but unread log contains normal End: must NOT be
        # misattributed as an abnormal process exit.
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        log2d = self.case / "pid_dead_normal_end.log"
        log2d.write_text("Time = 1.0\n"
                         "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"
                         "End\n", encoding="utf-8")
        mid2d = "m-p01-pid-dead-end"
        self.start_mon(mid2d, log2d, "--pid", str(dead.pid), interval="0.05",
                       report_interval="20")
        self.wait_for(lambda: self.state_of(mid2d)["status"] in ("failed", "finished"),
                      timeout=6)
        st2d = self.state_of(mid2d)
        self.assertEqual(st2d["status"], "finished")
        self.assertEqual(st2d["final_reason"], "normal_end")
        self.assertEqual(st2d["severity"], "normal")
        self.assertFalse(any(a["kind"] == "process_exit"
                             for a in st2d["anomalies"]))
        self.assertFalse(any(g["kind"] == "process_exit" for g in st2d["gaps"]))
        self.assertEqual(st2d["lines_read_total"], 3)

        # deterministic mid-run PID exit with unread FATAL backlog
        log3b = self.case / "pid_midrun_backlog.log"
        log3b.write_text("Time = 1.0\n"
                         "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                         encoding="utf-8")
        p_live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
        mid3b = "m-p01-pid-midrun"
        self.start_mon(mid3b, log3b, "--pid", str(p_live.pid),
                       "--max-read-bytes", "16", interval="0.06",
                       report_interval="20")
        self.wait_for(lambda: self.state_of(mid3b)["lines_read_total"] == 2, timeout=6)
        self.append_bytes(log3b, "Time = 2.0\n" +
                          "Solving for q, Initial residual = 0.3, Final residual = 1e-4, No Iterations = 1\n" +
                          "FOAM FATAL ERROR: midrun backlog after pid exit\n")
        p_live.terminate()
        p_live.wait()
        self.wait_for(lambda: self.state_of(mid3b)["status"] in ("failed", "finished"),
                      timeout=8)
        st3b = self.state_of(mid3b)
        self.assertEqual(st3b["status"], "failed")
        self.assertEqual(st3b["final_reason"], "abnormal_exit")
        self.assertEqual(st3b["lines_read_total"], 5)
        self.assertIn("fatal_error", [a["kind"] for a in st3b["anomalies"]])
        self.assertIn("process_exit", [a["kind"] for a in st3b["anomalies"]])
        self.assertEqual(st3b["severity"], "critical")

        # old End followed by restart content: old End must not end the monitor
        log4 = self.case / "end_restart.log"
        log4.write_bytes(first.encode() + b"Starting time loop\nTime = 2.0\nEnd\n")
        mid4 = "m-p01-restart"
        self.start_mon(mid4, log4, "--max-read-bytes", "32", interval="0.05",
                       report_interval="20")
        self.wait_for(lambda: self.state_of(mid4)["status"] == "finished", timeout=6)
        st4 = self.state_of(mid4)
        self.assertEqual(st4["final_reason"], "normal_end")
        self.assertEqual(st4["lines_read_total"], 6)
        self.assertIn("content_after_end", [g["kind"] for g in st4["gaps"]])
        self.assertGreaterEqual(st4["end_invalidations"], 1)

        # multiple sources: single source End must not terminate while another is active
        la = self.case / "multi_a.log"
        lb = self.case / "multi_b.log"
        la.write_text("Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                      encoding="utf-8")
        lb.write_text("Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                      encoding="utf-8")
        mid5 = "m-p01-multi"
        r, d = self.mon("start", "--id", mid5, "--cwd", str(self.case),
                        "--log", str(la), "--log", str(lb),
                        "--interval-s", "0.06", "--report-interval-s", "20",
                        "--control-poll-s", "0.03", "--duration-s", "20")
        self.assertEqual(r.returncode, 0, d)
        self._monitor_cleanup.append((self.state, mid5))
        self.wait_for(lambda: self.state_of(mid5)["severity"] == "normal"
                      and self.state_of(mid5)["end_seen"] is False)
        self.append_bytes(la, "End\n")
        self.wait_for(lambda: any(s["source"] == str(la.resolve())
                                  for s in self.state_of(mid5)["end_sources"]))
        time.sleep(0.2)
        st5 = self.state_of(mid5)
        self.assertEqual(st5["status"], "running")
        self.assertFalse(st5["end_seen"])
        self.assertIn(str(lb.resolve()), st5["sources_not_ended"])
        self.append_bytes(lb, "End\n")
        self.wait_for(lambda: self.state_of(mid5)["status"] == "finished", timeout=6)
        st6 = self.state_of(mid5)
        self.assertEqual(st6["final_reason"], "normal_end")
        self.assertTrue(st6["end_seen"])
        self.assertEqual(sorted(s["source"] for s in st6["end_sources"]),
                         sorted([str(la.resolve()), str(lb.resolve())]))
        self.assertEqual(st6["status"], "finished")

    def test_p0_6_authorization_revocation_live_recover_resume_update_and_denied_cwd(self):
        log = self.case / "auth.log"
        log.write_text("Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                       encoding="utf-8")
        other = self.home / "other_root"
        other.mkdir()
        base_cfg = (f'binary = "{FAKE}"\nmax_concurrent = 4\nqueue_timeout_s = 5\n'
                    'total_timeout_s = 10\nstall_timeout_s = 5\n')
        self.cfg_path.write_text(f'allowed_roots = ["{self.root}"]\n' + base_cfg,
                                 encoding="utf-8")
        mid = "m-auth"
        self.start_mon(mid, log, interval="0.06", report_interval="20")
        self.wait_for(lambda: self.state_of(mid)["checks"] >= 1
                      and self.state_of(mid)["lines_read_total"] == 2)
        # tighten allowed_roots while daemon is running: revoked path must not be read
        self.cfg_path.write_text(f'allowed_roots = ["{other}"]\n' + base_cfg,
                                 encoding="utf-8")
        self.wait_for(lambda: self.state_of(mid)["authorization"].get("ok") is False
                      and any(g["kind"] == "authorization_denied"
                              for g in self.state_of(mid)["gaps"]), timeout=6)
        lines_before = self.state_of(mid)["lines_read_total"]
        self.append_bytes(log, "Time = 9.0\n")
        time.sleep(0.35)
        st = self.state_of(mid)
        self.assertEqual(st["lines_read_total"], lines_before)
        self.assertEqual(st["data_status"], "unauthorized")
        self.assertEqual(st["severity"], "unknown")
        r, rep = self.mon("report", mid, "--full", "--json")
        self.assertFalse(rep["authorization"]["ok"])
        self.assertTrue(any("outside allowed_roots" in str(e.get("error"))
                            for e in rep["authorization"]["errors"]))
        self.assertTrue(any("authorization_failed" in u for u in rep["unknowns"]))
        # update is rejected by current authorization
        r, upd = self.mon("update", mid, "--interval-s", "0.2", "--json")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(upd["error_code"], "CWD_NOT_ALLOWED")
        self.assertTrue(self.state_of(mid)["daemon_pid"])
        # restore authorization: resumes from saved offset and processes new data
        self.cfg_path.write_text(f'allowed_roots = ["{self.root}"]\n' + base_cfg,
                                 encoding="utf-8")
        self.wait_for(lambda: self.state_of(mid)["authorization"].get("ok") is True
                      and any(g["kind"] == "authorization_restored"
                              for g in self.state_of(mid)["gaps"]), timeout=6)
        self.wait_for(lambda: self.state_of(mid)["lines_read_total"] > lines_before
                      and self.state_of(mid)["physical_time"] == 9.0, timeout=6)
        self.mon("stop", mid, "--wait", "5", "--json")

        # recover/resume after interruption with revoked authorization must fail closed
        log2 = self.case / "auth_recover.log"
        log2.write_text("Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                        encoding="utf-8")
        mid2 = "m-auth-recover"
        self.start_mon(mid2, log2, interval="0.06", report_interval="20")
        self.wait_for(lambda: self.state_of(mid2)["checks"] >= 1)
        os.kill(self.state_of(mid2)["daemon_pid"], signal.SIGKILL)
        time.sleep(0.12)
        self.cfg_path.write_text(f'allowed_roots = ["{other}"]\n' + base_cfg,
                                 encoding="utf-8")
        r, rec = self.mon("recover", mid2, "--json")
        self.assertEqual(r.returncode, 2)
        self.assertFalse(rec["ok"])
        self.assertEqual(rec["error_code"], "CWD_NOT_ALLOWED")
        self.assertTrue(any(x.get("action") == "recovery_denied"
                            for x in rec["results"]))
        time.sleep(0.15)
        self.assertEqual(self.state_of(mid2)["lines_read_total"], 2)
        ev = (self.state / "monitors" / mid2 / "events.jsonl").read_text()
        self.assertIn("recovery_denied", ev)
        r2, res2 = self.mon("resume", mid2, "--json")
        self.assertEqual(r2.returncode, 2)
        self.assertEqual(res2["error_code"], "CWD_NOT_ALLOWED")
        self.assertIn("resume_denied",
                      (self.state / "monitors" / mid2 / "events.jsonl").read_text())
        self.assertEqual(self.state_of(mid2)["lines_read_total"], 2)
        self.cfg_path.write_text(f'allowed_roots = ["{self.root}"]\n' + base_cfg,
                                 encoding="utf-8")
        r3, rec3 = self.mon("recover", mid2, "--json")
        self.assertEqual(r3.returncode, 0, rec3)
        self.assertEqual(rec3["results"][0]["action"], "recovered")
        self.wait_for(lambda: self.state_of(mid2)["status"] == "running")
        self.mon("stop", mid2, "--wait", "5", "--json")

        # denied cwd on start (path inside allowed_roots but in extra_deny_paths)
        denied_cwd = self.root / "denied_cwd"
        denied_cwd.mkdir()
        log3 = self.root / "denied_cwd_log.txt"
        log3.write_text("Time = 1.0\n", encoding="utf-8")
        self.cfg_path.write_text(
            f'allowed_roots = ["{self.root}"]\nextra_deny_paths = ["{denied_cwd}"]\n'
            + base_cfg, encoding="utf-8")
        r4, d4 = self.mon("start", "--id", "m-denied-cwd", "--cwd", str(denied_cwd),
                          "--log", str(log3), "--interval-s", "0.1")
        self.assertEqual(r4.returncode, 2)
        self.assertEqual(d4["error_code"], "CWD_NOT_ALLOWED")
        self.assertIn("denied", d4["error"])
        self.assertFalse((self.state / "monitors" / "m-denied-cwd").exists())

    def test_p1_2_pause_rotation_drains_old_tail_and_reports_unrecoverable_tail(self):
        # old tail appended while paused, rotated multiple times preserving inode
        log = self.case / "p12.log"
        init_lines = ["Time = 1.0\n",
                      "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"]
        log.write_text("".join(init_lines), encoding="utf-8")
        mid = "m-p12-oldtail"
        self.start_mon(mid, log, interval="0.06", report_interval="20")
        self.wait_for(lambda: self.state_of(mid)["lines_read_total"] == 2)
        r, pz = self.mon("pause", mid, "--json")
        self.assertEqual(r.returncode, 0, pz)
        self.append_bytes(log, "FOAM FATAL ERROR: old tail while paused\n")
        p1 = self.case / "p12.log.1"
        p2 = self.case / "p12.log.2"
        os.rename(log, p1)
        os.rename(p1, p2)
        log.write_text("Time = 1.0\nSolving for p, Initial residual = 0.3, Final residual = 1e-4, No Iterations = 1\n",
                       encoding="utf-8")
        r, rs = self.mon("resume", mid, "--json")
        self.assertEqual(r.returncode, 0, rs)
        self.wait_for(lambda: self.state_of(mid)["files"][str(log.resolve())]["generation"] >= 1
                      and any(a["kind"] == "fatal_error"
                              for a in self.state_of(mid)["anomalies"]), timeout=8)
        st = self.state_of(mid)
        fatal = [a for a in st["anomalies"] if a["kind"] == "fatal_error"][0]
        self.assertEqual(fatal["evidence_path"], str(p2.resolve()))
        self.assertEqual(fatal["source"], str(log.resolve()))
        self.assertEqual(fatal["generation"], 0)
        self.assertEqual(fatal["first_line"], 3)
        self.assertEqual(fatal["severity"], "critical")
        gap_rot = [g for g in st["gaps"] if g["kind"] == "log_rotated"][0]
        self.assertEqual(gap_rot["old_path"], str(p2.resolve()))
        self.assertTrue(gap_rot["tail_recoverable"])
        self.assertEqual(gap_rot["tail_bytes"], len("FOAM FATAL ERROR: old tail while paused\n"))
        self.assertTrue(any(g["kind"] == "rotated_tail_drained" for g in st["gaps"]))
        self.assertGreaterEqual(st["lines_read_total"], 5)
        self.assertEqual(st["severity"], "critical")
        self.mon("stop", mid, "--wait", "5", "--json")

        # partial (no newline) old tail is flushed as unterminated line on rotation
        log2 = self.case / "p12_partial.log"
        log2.write_text("".join(init_lines), encoding="utf-8")
        mid2 = "m-p12-partial"
        self.start_mon(mid2, log2, interval="0.06", report_interval="20")
        self.wait_for(lambda: self.state_of(mid2)["lines_read_total"] == 2)
        self.mon("pause", mid2, "--json")
        self.append_bytes(log2, "FOAM FATAL ERROR: partial old tail")
        old2 = self.case / "p12_partial.log.1"
        os.rename(log2, old2)
        log2.write_text("Time = 1.0\nSolving for p, Initial residual = 0.3, Final residual = 1e-4, No Iterations = 1\n",
                        encoding="utf-8")
        self.mon("resume", mid2, "--json")
        self.wait_for(lambda: any(a["kind"] == "fatal_error"
                                  for a in self.state_of(mid2)["anomalies"]), timeout=8)
        st2 = self.state_of(mid2)
        fatal2 = [a for a in st2["anomalies"] if a["kind"] == "fatal_error"][0]
        self.assertTrue(fatal2.get("unterminated_tail"))
        self.assertEqual(fatal2["evidence_path"], str(old2.resolve()))
        self.assertIn("partial_line_at_rotation", [g["kind"] for g in st2["gaps"]])
        self.assertEqual(st2["severity"], "critical")
        self.mon("stop", mid2, "--wait", "5", "--json")

        # old file disappears entirely (moved outside source dir): explicit gap,
        # degraded credibility and unknown severity, not normal
        log3 = self.case / "p12_lost.log"
        log3.write_text("".join(init_lines), encoding="utf-8")
        mid3 = "m-p12-lost"
        self.start_mon(mid3, log3, interval="0.06", report_interval="20")
        self.wait_for(lambda: self.state_of(mid3)["lines_read_total"] == 2)
        self.mon("pause", mid3, "--json")
        self.append_bytes(log3, "FOAM FATAL ERROR: tail moved away\n")
        lost_dest = self.outside / "p12_lost_old.bin"
        os.rename(log3, lost_dest)
        log3.write_text("Time = 1.0\nSolving for p, Initial residual = 0.3, Final residual = 1e-4, No Iterations = 1\n",
                        encoding="utf-8")
        self.mon("resume", mid3, "--json")
        self.wait_for(lambda: any(g["kind"] == "rotated_tail_unavailable"
                                  for g in self.state_of(mid3)["gaps"]), timeout=8)
        st3 = self.state_of(mid3)
        gap = [g for g in st3["gaps"] if g["kind"] == "rotated_tail_unavailable"][-1]
        self.assertFalse(gap["tail_recoverable"])
        self.assertEqual(gap["credibility"], "tail_unavailable_unknown_bytes")
        self.assertEqual(st3["severity"], "unknown")
        self.assertEqual(st3["coverage_credibility"], "incomplete")
        r, rep = self.mon("report", mid3, "--full", "--json")
        self.assertEqual(rep["severity"], "unknown")
        self.assertEqual(rep["coverage"]["credibility"], "incomplete")
        self.assertTrue(any("unrecovered_log_gaps" in u for u in rep["unknowns"]))
        self.assertTrue(any("不提供" in x or "无法保证" in x
                            for x in rep["limitations"] if "数据" in x or "保证" in x))
        self.mon("stop", mid3, "--wait", "5", "--json")

    def test_p1_3_per_source_generation_isolation_and_single_end_not_final(self):
        rules = self.case / "p13_rules.json"
        rules.write_text(json.dumps({"version": "p13", "metrics": [{
            "name": "energy", "pattern": r"energy\s*=\s*(?P<value>\S+)",
            "unit": "1", "min": -0.01, "max": 0.01, "severity": "abnormal"}]}),
            encoding="utf-8")
        la = self.case / "p13_a.log"
        lb = self.case / "p13_b.log"
        header = "Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"
        la.write_text(header + "energy = 0.001\n", encoding="utf-8")
        lb.write_text(header + "energy = 0.002\n", encoding="utf-8")
        mid = "m-p13"
        r, d = self.mon("start", "--id", mid, "--cwd", str(self.case),
                        "--log", str(la), "--log", str(lb), "--rules", str(rules),
                        "--interval-s", "0.06", "--report-interval-s", "20",
                        "--control-poll-s", "0.03", "--duration-s", "30")
        self.assertEqual(r.returncode, 0, d)
        self._monitor_cleanup.append((self.state, mid))
        self.wait_for(lambda: self.state_of(mid)["severity"] == "normal"
                      and self.state_of(mid)["rules"].get("status") == "ok")
        src_a, src_b = str(la.resolve()), str(lb.resolve())
        # both sources advance 1 -> 2; no cross-source false rollback
        self.append_bytes(la, "Time = 2.0\nenergy = 0.8\n")
        self.append_bytes(lb, "Time = 2.0\nenergy = 0.002\n")
        self.wait_for(lambda: self.state_of(mid)["source_states"][src_a]["physical_time"] == 2.0
                      and self.state_of(mid)["source_states"][src_b]["physical_time"] == 2.0)
        st = self.state_of(mid)
        self.assertEqual(st["time_rollbacks"], 0)
        self.assertFalse(any(a["kind"] == "time_rollback" for a in st["anomalies"]))
        viol = [a for a in st["anomalies"] if a["kind"] == "rule_violation"]
        self.assertEqual(len(viol), 1)
        self.assertEqual(viol[0]["source"], src_a)
        self.assertEqual(viol[0]["last_value"], 0.8)
        self.assertEqual(st["metrics_by_source"][src_a]["metrics"]["energy"]["last"], 0.8)
        self.assertEqual(st["metrics_by_source"][src_b]["metrics"]["energy"]["last"], 0.002)
        # rotate source A to new generation lacking energy; old value must not fill it
        old_a = self.case / "p13_a.log.1"
        os.rename(la, old_a)
        la.write_text("Time = 0.1\nSolving for p, Initial residual = 0.3, Final residual = 1e-4, No Iterations = 1\n",
                      encoding="utf-8")
        self.wait_for(lambda: self.state_of(mid)["files"][src_a]["generation"] >= 1
                      and self.state_of(mid)["files"][src_a]["line"] >= 2, timeout=6)
        st2 = self.state_of(mid)
        self.assertEqual(st2["time_rollbacks"], 0)
        self.assertNotIn("energy", st2["metrics_by_source"][src_a]["metrics"])
        self.assertIn(src_a + "#g0", st2["historical_metrics"])
        self.assertEqual(st2["metrics_by_source"][src_b]["metrics"]["energy"]["last"], 0.002)
        self.assertIn("energy", [m["rule"] for m in
                                st2["rules_observation"]["missing_observations"]])
        self.assertNotEqual(st2["severity"], "normal")
        # old-generation anomaly remains historical/open, not recovered by new gen
        old_anom = [a for a in st2["anomalies"] if a["kind"] == "rule_violation"][0]
        self.assertFalse(old_anom["recovered"])
        self.assertEqual(old_anom["generation"], 0)
        # append fresh energy in new gen A: current observation restored, old anomaly
        # still not recovered, and old 0.8 is not used as new gen value
        self.append_bytes(la, "energy = 0.001\n")
        self.wait_for(lambda: "energy" in self.state_of(mid)["metrics_by_source"][src_a]["metrics"]
                      and not self.state_of(mid)["rules_observation"]["missing_observations"],
                      timeout=6)
        st3 = self.state_of(mid)
        self.assertEqual(st3["metrics_by_source"][src_a]["metrics"]["energy"]["last"], 0.001)
        self.assertEqual(st3["metrics_by_source"][src_a]["metrics"]["energy"]["generation"], 1)
        old_anom2 = [a for a in st3["anomalies"] if a["kind"] == "rule_violation"][0]
        self.assertFalse(old_anom2["recovered"])
        self.assertEqual(len([a for a in st3["anomalies"]
                              if a["kind"] == "rule_violation"]), 1)
        self.mon("stop", mid, "--wait", "5", "--json")

        # two simple sources: single source End is not enough; both End -> final normal
        lx = self.case / "end_x.log"
        ly = self.case / "end_y.log"
        lx.write_text(header, encoding="utf-8")
        ly.write_text(header, encoding="utf-8")
        mid2 = "m-p13-end"
        r, d = self.mon("start", "--id", mid2, "--cwd", str(self.case),
                        "--log", str(lx), "--log", str(ly),
                        "--interval-s", "0.06", "--report-interval-s", "20",
                        "--control-poll-s", "0.03", "--duration-s", "20")
        self.assertEqual(r.returncode, 0, d)
        self._monitor_cleanup.append((self.state, mid2))
        self.wait_for(lambda: self.state_of(mid2)["severity"] == "normal")
        self.append_bytes(lx, "End\n")
        self.wait_for(lambda: any(s["source"] == str(lx.resolve())
                                  for s in self.state_of(mid2)["end_sources"]))
        time.sleep(0.2)
        stx = self.state_of(mid2)
        self.assertEqual(stx["status"], "running")
        self.assertFalse(stx["end_seen"])
        self.assertIn(str(ly.resolve()), stx["sources_not_ended"])
        self.append_bytes(ly, "End\n")
        self.wait_for(lambda: self.state_of(mid2)["status"] == "finished", timeout=6)
        st4 = self.state_of(mid2)
        self.assertEqual(st4["final_reason"], "normal_end")
        self.assertTrue(st4["end_seen"])
        self.assertEqual(st4["severity"], "normal")
        self.assertEqual(sorted(s["source"] for s in st4["end_sources"]),
                         sorted([str(lx.resolve()), str(ly.resolve())]))

    def test_p0_2_inplace_rewrite_equal_and_longer_detected(self):
        for mode in ("longer", "equal"):
            with self.subTest(mode=mode):
                mid = f"m-rewrite-{mode}"
                log = self.case / f"rewrite_{mode}.log"
                old_text = ("Time = 1.0\n"
                            "Solving for p, Initial residual = 0.4, Final residual = 1e-4, No Iterations = 1\n")
                log.write_text(old_text, encoding="utf-8")
                ino0 = log.stat().st_ino
                old_size = log.stat().st_size
                self.start_mon(mid, log, interval="0.06", report_interval="20")
                self.wait_for(lambda: self.state_of(mid)["lines_read_total"] == 2
                              and self.state_of(mid)["checks"] >= 1)
                self.assertEqual(self.state_of(mid)["files"][str(log.resolve())]["offset"], old_size)
                fatal_line = "FOAM FATAL ERROR: in-place rewrite start\n"
                if mode == "equal":
                    pad_len = max(0, old_size - len(fatal_line))
                    new_text = fatal_line + ("#" * max(0, pad_len - 1) + "\n" if pad_len > 0 else "")
                    new_text = new_text[:old_size]
                    if not new_text.endswith("\n"):
                        new_text = fatal_line + ("#" * (old_size - len(fatal_line) - 1)) + "\n"
                    while len(new_text) < old_size:
                        new_text += " " * 0
                        new_text += "x"
                    new_bytes = new_text.encode()[:old_size]
                else:
                    new_bytes = (fatal_line + "Time = 2.0\n" +
                                 "Solving for p, Initial residual = 0.1, Final residual = 1e-5, No Iterations = 1\n" +
                                 "#" * max(64, old_size) + "\n").encode()
                with open(log, "r+b") as fh:
                    fh.seek(0)
                    fh.truncate(0)
                    fh.write(new_bytes)
                    fh.flush()
                self.assertEqual(log.stat().st_ino, ino0)
                self.wait_for(lambda: self.state_of(mid)["files"][str(log.resolve())]["rewrites"] >= 1
                              and any(a["kind"] == "fatal_error"
                                      for a in self.state_of(mid)["anomalies"]), timeout=6)
                st = self.state_of(mid)
                self.assertGreaterEqual(st["files"][str(log.resolve())]["generation"], 1)
                kinds = [a["kind"] for a in st["anomalies"]]
                self.assertIn("log_rewrite", kinds)
                self.assertIn("fatal_error", kinds)
                gaps = [g["kind"] for g in st["gaps"]]
                self.assertIn("log_rewritten", gaps)
                fatal = [a for a in st["anomalies"] if a["kind"] == "fatal_error"][0]
                self.assertEqual(fatal["severity"], "critical")
                self.assertEqual(fatal["first_line"], 1)
                self.assertEqual(fatal["first_offset"], 0)
                self.assertEqual(fatal["generation"], st["files"][str(log.resolve())]["generation"])
                self.assertEqual(st["severity"], "critical")
                r, rep = self.mon("report", mid, "--full", "--json")
                self.assertEqual(r.returncode, 0)
                self.assertGreaterEqual(rep["coverage"]["rewrites"], 1)
                self.assertIn("continuity_window_bytes", rep["coverage"])
                self.assertTrue(any("continuity_window_bytes" in x
                                    for x in rep["limitations"]))
                self.mon("stop", mid, "--wait", "5", "--json")

    def test_p0_3_rules_missing_invalid_changed_and_fresh_observation(self):
        rules = self.case / "energy_rules.json"
        rules.write_text(json.dumps({
            "version": "r1",
            "metrics": [{
                "name": "energy_imbalance", "pattern": r"energy\s*=\s*(?P<value>\S+)",
                "unit": "1", "min": -0.01, "max": 0.01, "severity": "abnormal"}]}),
            encoding="utf-8")
        log = self.case / "rules.log"
        log.write_text("Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"
                       "energy = 0.001\n", encoding="utf-8")
        mid = "m-rules"
        self.start_mon(mid, log, "--rules", str(rules), interval="0.06", report_interval="20")
        self.wait_for(lambda: self.state_of(mid)["rules"].get("status") == "ok"
                      and self.state_of(mid)["severity"] == "normal")
        st = self.state_of(mid)
        old_gen = st["rules_generation"]
        old_sha = st["rules"]["sha256"]
        self.assertEqual(st["rules"]["version"], "r1")
        # initial rule load is not a rules_changed event
        self.assertFalse(any(g["kind"] == "rules_changed" for g in st["gaps"]))
        self.assertEqual(st["rules"]["version_id"], "r1")
        self.assertEqual(len(old_sha), 64)
        self.assertEqual(st["rules"]["generation"], old_gen)
        # interrupt, move rules away, append 0.8, recover
        os.kill(st["daemon_pid"], signal.SIGKILL)
        time.sleep(0.12)
        moved = self.case / "energy_rules.moved.json"
        rules.rename(moved)
        self.append_bytes(log, "energy = 0.8\n")
        r, rec = self.mon("recover", mid, "--json")
        self.assertEqual(r.returncode, 0, rec)
        self.wait_for(lambda: self.state_of(mid)["rules"].get("status") == "missing"
                      and self.state_of(mid)["lines_read_total"] >= 4)
        st = self.state_of(mid)
        self.assertTrue(st["rules"]["required"])
        self.assertIn("missing", st["rules"]["error"])
        self.assertGreater(st["rules"]["generation"], old_gen)
        self.assertEqual(st["severity"], "unknown")
        self.assertNotIn("energy_imbalance", st["metrics"])
        src = str(log.resolve())
        self.assertNotIn("energy_imbalance",
                         st["metrics_by_source"][src]["metrics"])
        self.assertIn("energy_imbalance",
                      [m["rule"] for m in st["rules_observation"]["missing_observations"]])
        self.assertTrue(any(g["kind"] == "rules_missing" for g in st["gaps"]))
        self.assertGreater(st["unparsed_lines_total"], 0)
        r, rep = self.mon("report", mid, "--full", "--json")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(rep["rules"]["status"], "missing")
        self.assertEqual(rep["rules"]["last_known"]["sha256"], old_sha)
        self.assertNotIn("energy_imbalance", rep["coupling"]["observed_rule_metrics"])
        self.assertIn("energy_imbalance", rep["coupling"]["unavailable_rule_metrics"])
        self.assertTrue(rep["coupling"]["stale_rule_metrics"])
        self.assertNotEqual(rep["severity"], "normal")
        self.assertTrue(any("rules_unavailable" in u for u in rep["unknowns"]))
        # check old value not presented as current metrics anywhere
        cur_metrics = rep["metrics_by_source"][src]["metrics"]
        self.assertNotIn("energy_imbalance", cur_metrics)
        # restore rules (same content): explicit new generation, still needs fresh observation
        moved.rename(rules)
        self.wait_for(lambda: self.state_of(mid)["rules"].get("status") == "ok"
                      and self.state_of(mid)["rules_generation"] > st["rules_generation"])
        st2 = self.state_of(mid)
        self.assertEqual(st2["severity"], "unknown")
        self.assertIn("energy_imbalance",
                      [m["rule"] for m in st2["rules_observation"]["missing_observations"]])
        self.assertTrue(any(g["kind"] == "rules_restored" for g in st2["gaps"]))
        self.assertNotIn("energy_imbalance", st2["metrics"])
        # fresh observation under restored rules makes it current and normal
        self.append_bytes(log, "energy = 0.001\n")
        self.wait_for(lambda: "energy_imbalance" in self.state_of(mid)["metrics"]
                      and self.state_of(mid)["severity"] == "normal", timeout=6)
        st3 = self.state_of(mid)
        m_energy = st3["metrics_by_source"][src]["metrics"]["energy_imbalance"]
        self.assertEqual(m_energy["last"], 0.001)
        self.assertEqual(m_energy["last_rule_generation"], st3["rules_generation"])
        # live rule version/threshold change: explicit change, stale values, fresh observation
        self.atomic_write(rules, json.dumps({
            "version": "r2",
            "metrics": [{
                "name": "energy_imbalance", "pattern": r"energy\s*=\s*(?P<value>\S+)",
                "unit": "1", "min": -1.0, "max": 1.0, "severity": "abnormal"}]}))
        self.wait_for(lambda: self.state_of(mid)["rules"].get("version") == "r2"
                      and any(g["kind"] == "rules_changed" for g in self.state_of(mid)["gaps"]),
                      timeout=6)
        st4 = self.state_of(mid)
        self.assertGreater(st4["rules_generation"], st3["rules_generation"])
        self.assertEqual(st4["severity"], "unknown")
        self.assertNotIn("energy_imbalance", st4["metrics"])
        self.append_bytes(log, "energy = 0.8\n")
        self.wait_for(lambda: "energy_imbalance" in self.state_of(mid)["metrics"]
                      and self.state_of(mid)["severity"] == "normal", timeout=6)
        st5 = self.state_of(mid)
        self.assertEqual(st5["rules"]["version_id"], "r2")
        self.assertEqual(st5["metrics_by_source"][src]["metrics"]["energy_imbalance"]["last"], 0.8)
        # corrupted rules JSON -> explicit invalid state, unknown (not normal)
        self.atomic_write(rules, '{"version": "r3", "metrics": [')
        self.wait_for(lambda: self.state_of(mid)["rules"].get("status") == "invalid",
                      timeout=6)
        st6 = self.state_of(mid)
        self.assertEqual(st6["severity"], "unknown")
        self.assertIn("invalid", st6["rules"]["error"].lower())
        self.assertTrue(any(g["kind"] == "rules_invalid" for g in st6["gaps"]))
        # denied rules (replaced by a symlink): explicit denied status, unknown
        valid_r3 = json.dumps({"version": "r3", "metrics": [{
            "name": "energy_imbalance", "pattern": r"energy\s*=\s*(?P<value>\S+)",
            "unit": "1", "min": -0.01, "max": 0.01, "severity": "abnormal"}]})
        target = self.case / "energy_rules_target.json"
        target.write_text(valid_r3, encoding="utf-8")
        rules.unlink()
        rules.symlink_to(target)
        self.wait_for(lambda: self.state_of(mid)["rules"].get("status") == "denied",
                      timeout=6)
        st7 = self.state_of(mid)
        self.assertEqual(st7["severity"], "unknown")
        self.assertIn("symlink", st7["rules"]["error"].lower())
        self.assertTrue(any(g["kind"] == "rules_denied" for g in st7["gaps"]))
        # restore regular rules file: needs fresh observation before normal
        rules.unlink()
        self.atomic_write(rules, valid_r3)
        self.wait_for(lambda: self.state_of(mid)["rules"].get("status") == "ok"
                      and self.state_of(mid)["rules"].get("version") == "r3",
                      timeout=6)
        st8 = self.state_of(mid)
        self.assertEqual(st8["severity"], "unknown")
        self.assertIn("energy_imbalance",
                      [m["rule"] for m in st8["rules_observation"]["missing_observations"]])
        self.append_bytes(log, "energy = 0.001\n")
        self.wait_for(lambda: "energy_imbalance" in self.state_of(mid)["metrics"]
                      and self.state_of(mid)["severity"] == "normal", timeout=6)
        self.mon("stop", mid, "--wait", "5", "--json")

    def test_p0_4_same_line_multiple_ranks_all_matches_and_recovery(self):
        rules = self.case / "rank_rules.json"
        rules.write_text(json.dumps({"metrics": [{
            "name": "energy", "pattern": r"energy\s*=\s*(?P<value>\S+)",
            "unit": "1", "min": -1.0, "max": 0.01, "severity": "abnormal"}]}),
            encoding="utf-8")
        for order_name, line in (
                ("r0_first", "rank0 energy = 0.001 rank1 energy = 0.8"),
                ("r1_first", "rank1 energy = 0.8 rank0 energy = 0.001")):
            with self.subTest(order=order_name):
                mid = f"m-rank-{order_name}"
                log = self.case / f"rank_{order_name}.log"
                log.write_text("Time = 1.0\n" + line + "\n", encoding="utf-8")
                self.start_mon(mid, log, "--rules", str(rules), interval="0.06",
                               report_interval="20")
                self.wait_for(lambda: len(self.state_of(mid)["anomalies"]) >= 1
                              and self.state_of(mid)["lines_read_total"] == 2)
                st = self.state_of(mid)
                viol = [a for a in st["anomalies"] if a["kind"] == "rule_violation"]
                self.assertEqual(len(viol), 1)
                a = viol[0]
                self.assertEqual(a["source_unit"], "rank1")
                self.assertEqual(a["last_value"], 0.8)
                self.assertEqual(a["unit"], "1")
                self.assertEqual(a["first_line"], 2)
                self.assertEqual(a["column"], line.index("energy", line.index("rank1")))
                self.assertEqual(a["count"], 1)
                self.assertFalse(a["recovered"])
                src = str(log.resolve())
                m = st["metrics_by_source"][src]["metrics"]["energy"]
                self.assertEqual(m["by_unit"]["rank0"]["last"], 0.001)
                self.assertEqual(m["by_unit"]["rank1"]["last"], 0.8)
                self.assertEqual(m["by_unit"]["rank1"]["max"], 0.8)
                if order_name == "r0_first":
                    # repeat violation on rank1, rank0 update, then rank1 recovery
                    self.append_bytes(log, "rank1 energy = 0.5 rank0 energy = 0.002\n")
                    self.wait_for(lambda: any(a["count"] >= 2 for a in self.state_of(mid)["anomalies"]))
                    a2 = [x for x in self.state_of(mid)["anomalies"]
                          if x["kind"] == "rule_violation"][0]
                    self.assertEqual(a2["last_value"], 0.5)
                    self.assertEqual(a2["extreme_value"], 0.8)
                    self.assertEqual(a2["max_value"], 0.8)
                    self.assertEqual(a2["min_value"], 0.5)
                    self.assertEqual(a2["last_line"], 3)
                    self.append_bytes(log, "rank1 energy = 0.003 rank0 energy = 0.004\n")
                    self.wait_for(lambda: any(x["kind"] == "rule_violation" and x["recovered"]
                                              for x in self.state_of(mid)["anomalies"]))
                    st2 = self.state_of(mid)
                    self.assertEqual([x["kind"] for x in st2["anomalies"]].count("rule_violation"), 1)
                    rec = [x for x in st2["anomalies"] if x["kind"] == "rule_violation"][0]
                    self.assertTrue(rec["recovered"])
                    self.assertEqual(rec["recovered_value"], 0.003)
                    self.assertEqual(rec["recovered_line"], 4)
                    self.assertEqual(rec["duration_s"] >= 0, True)
                self.mon("stop", mid, "--wait", "5", "--json")

    def test_p1_1_model_scheduler_equal_multiple_budget_and_controlled_clock(self):
        # Pure scheduling helper under explicit controlled clock values.
        m = load_module(self.home, state=self.state / "unit_sched")
        self.assertAlmostEqual(m._monitor_advance_due(100.0, 0.18, 100.0), 100.18, places=9)
        self.assertAlmostEqual(m._monitor_advance_due(100.18, 0.18, 100.18), 100.36, places=9)
        nxt = m._monitor_advance_due(100.18, 0.18, 100.50)
        self.assertGreater(nxt, 100.50)
        self.assertLessEqual(nxt, 100.68)
        self.assertAlmostEqual(nxt, 100.54, places=9)
        self.assertGreater(m._monitor_advance_due(100.0, 0.24, 100.72), 100.72)
        # Isolated daemon: equal check/report period triggers model exactly once (max 1)
        log = self.case / "sched_equal.log"
        log.write_text("Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                       encoding="utf-8")
        mid = "m-sched-eq"
        self.start_mon(mid, log, "--model-analysis", "--max-model-requests", "1",
                       "--model-timeout-s", "5", interval="0.18", report_interval="0.18",
                       control="0.03")
        self.wait_for(lambda: self.state_of(mid)["model_requests"] == 1
                      and self.state_of(mid)["report_seq"] >= 2, timeout=8)
        time.sleep(0.55)
        st = self.state_of(mid)
        self.assertEqual(st["model_requests"], 1)
        self.assertEqual(st["model_errors"], 0)
        self.assertEqual(len(self.fake_entries()), 1)
        self.assertGreaterEqual(st["scheduler"]["scheduled_report_count"], 2)
        r, rep = self.mon("report", mid, "--full", "--json")
        self.assertEqual(rep["model"]["model_requests"], 1)
        self.assertTrue(any(x.get("skipped") == "max_model_requests_reached"
                            for x in st.get("model_skipped", [])))
        self.mon("stop", mid, "--wait", "5", "--json")
        if self.fake_log.exists():
            self.fake_log.unlink()
        # Multiples: check 0.12, report 0.24 -> scheduled analysis once at report due
        log2 = self.case / "sched_multi.log"
        log2.write_text("Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                        encoding="utf-8")
        mid2 = "m-sched-mul"
        self.start_mon(mid2, log2, "--model-analysis", "--max-model-requests", "1",
                       "--model-timeout-s", "5", interval="0.12", report_interval="0.24",
                       control="0.03")
        self.wait_for(lambda: self.state_of(mid2)["model_requests"] == 1, timeout=8)
        st2 = self.state_of(mid2)
        self.assertGreaterEqual(st2["checks"], 1)
        self.assertEqual(st2["model_requests"], 1)
        time.sleep(0.45)
        self.assertEqual(self.state_of(mid2)["model_requests"], 1)
        self.mon("stop", mid2, "--wait", "5", "--json")
        if self.fake_log.exists():
            self.fake_log.unlink()
        # Budget exhausted after first request while max_model_requests allows more
        log3 = self.case / "sched_budget.log"
        log3.write_text("Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                        encoding="utf-8")
        mid3 = "m-sched-budget"
        self.start_mon(mid3, log3, "--model-analysis", "--max-model-requests", "3",
                       "--budget", "0.0001", "--model-timeout-s", "5",
                       interval="0.12", report_interval="0.18", control="0.03")
        self.wait_for(lambda: self.state_of(mid3)["model_requests"] == 1
                      and any(x.get("skipped") == "budget_exhausted"
                              for x in self.state_of(mid3).get("model_skipped", [])),
                      timeout=8)
        time.sleep(0.35)
        st3 = self.state_of(mid3)
        self.assertEqual(st3["model_requests"], 1)
        self.assertGreaterEqual(st3["model_cost_usd_total"], 0.001)
        self.mon("stop", mid3, "--wait", "5", "--json")
        # Model timeout: isolated slow binary; monitoring continues and error recorded
        slow_bin = self.home / "slow_fake_claude.sh"
        slow_bin.write_text("#!/bin/sh\nsleep 3\n", encoding="utf-8")
        slow_bin.chmod(0o755)
        self.write_config(binary=f'"{slow_bin}"')
        log4 = self.case / "sched_timeout.log"
        log4.write_text("Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                        encoding="utf-8")
        mid4 = "m-sched-timeout"
        self.start_mon(mid4, log4, "--model-analysis", "--max-model-requests", "1",
                       "--model-timeout-s", "0.25", interval="0.10",
                       report_interval="0.15", control="0.03")
        self.wait_for(lambda: self.state_of(mid4)["model_errors"] >= 1, timeout=10)
        st4 = self.state_of(mid4)
        self.assertEqual(st4["model_requests"], 1)
        self.assertEqual(st4["status"], "running")
        self.assertIn("model_analyses", st4)
        self.assertFalse(st4["model_analyses"][0]["ok"])
        self.wait_for(lambda: self.state_of(mid4)["checks"] >= 2, timeout=6)
        self.mon("stop", mid4, "--wait", "5", "--json")
        # Missing binary: scheduled model request fails cleanly, monitoring continues
        self.write_config(binary=f'"{self.case / "missing_claude_binary"}"')
        log5 = self.case / "sched_missing_bin.log"
        log5.write_text("Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                        encoding="utf-8")
        mid5 = "m-sched-missing-bin"
        self.start_mon(mid5, log5, "--model-analysis", "--max-model-requests", "1",
                       "--model-timeout-s", "2", interval="0.10",
                       report_interval="0.15", control="0.03")
        self.wait_for(lambda: self.state_of(mid5)["model_errors"] >= 1, timeout=8)
        st5 = self.state_of(mid5)
        self.assertEqual(st5["model_requests"], 1)
        self.assertEqual(st5["status"], "running")
        self.assertFalse(st5["model_analyses"][0]["ok"])
        self.mon("stop", mid5, "--wait", "5", "--json")
        self.write_config()

    def test_stop_on_status_semantics_and_unknown_not_note(self):
        fatal = self.case / "stop_fatal.log"
        fatal.write_text("Time = 1.0\nFOAM FATAL ERROR: boom\n", encoding="utf-8")
        mid = "m-stop-normal-fatal"
        self.start_mon(mid, fatal, "--stop-on-status", "normal", interval="0.06",
                       report_interval="20")
        self.wait_for(lambda: self.state_of(mid)["checks"] >= 2
                      and self.state_of(mid)["severity"] == "critical", timeout=6)
        st = self.state_of(mid)
        self.assertEqual(st["status"], "running")
        self.assertIsNone(st["final_reason"])
        self.assertEqual(st["severity"], "critical")
        self.mon("stop", mid, "--wait", "5", "--json")

        normal = self.case / "stop_normal.log"
        normal.write_text("Time = 1.0\n"
                          "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                          encoding="utf-8")
        mid2 = "m-stop-normal-ok"
        self.start_mon(mid2, normal, "--stop-on-status", "normal", interval="0.06",
                       report_interval="20")
        self.wait_for(lambda: self.state_of(mid2)["status"] == "stopped", timeout=6)
        st2 = self.state_of(mid2)
        self.assertEqual(st2["final_reason"], "stop_on_status:normal")
        self.assertEqual(st2["severity"], "normal")

        unknown = self.case / "stop_unknown.log"
        unknown.write_text("plain unrecognized line only\n", encoding="utf-8")
        mid3 = "m-stop-note-unknown"
        self.start_mon(mid3, unknown, "--stop-on-status", "note", interval="0.06",
                       report_interval="20")
        self.wait_for(lambda: self.state_of(mid3)["checks"] >= 3
                      and self.state_of(mid3)["severity"] == "unknown", timeout=6)
        st3 = self.state_of(mid3)
        self.assertEqual(st3["status"], "running")
        self.assertIsNone(st3["final_reason"])
        self.assertEqual(st3["severity"], "unknown")
        self.mon("stop", mid3, "--wait", "5", "--json")
        # unknown is itself a valid positive stop target
        mid4 = "m-stop-unknown-ok"
        self.start_mon(mid4, unknown, "--stop-on-status", "unknown",
                       interval="0.06", report_interval="20")
        self.wait_for(lambda: self.state_of(mid4)["status"] == "stopped", timeout=6)
        st4 = self.state_of(mid4)
        self.assertEqual(st4["final_reason"], "stop_on_status:unknown")
        self.assertEqual(st4["severity"], "unknown")

    def test_paused_authorization_and_rules_revocation_refresh_derived_status(self):
        rules = self.case / "paused_rules.json"
        rules.write_text(json.dumps({"version": "p1", "metrics": [{
            "name": "energy", "pattern": r"energy\s*=\s*(?P<value>\S+)",
            "unit": "1", "min": -0.01, "max": 0.01, "severity": "abnormal"}]}),
            encoding="utf-8")
        log = self.case / "paused.log"
        log.write_text("Time = 1.0\n"
                       "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"
                       "energy = 0.001\n", encoding="utf-8")
        base_cfg = (f'binary = "{FAKE}"\nmax_concurrent = 4\nqueue_timeout_s = 5\n'
                    'total_timeout_s = 10\nstall_timeout_s = 5\n')
        self.atomic_write(self.cfg_path,
                          f'allowed_roots = ["{self.root}"]\n' + base_cfg)
        mid = "m-paused-derived"
        r, d = self.mon("start", "--id", mid, "--cwd", str(self.case),
                        "--log", str(log), "--rules", str(rules),
                        "--interval-s", "0.06", "--report-interval-s", "20",
                        "--control-poll-s", "0.03", "--duration-s", "20")
        self.assertEqual(r.returncode, 0, d)
        self._monitor_cleanup.append((self.state, mid))
        self.wait_for(lambda: self.state_of(mid)["severity"] == "normal"
                      and self.state_of(mid)["rules"].get("status") == "ok")
        r, pz = self.mon("pause", mid, "--json")
        self.assertEqual(r.returncode, 0, pz)
        # revoke authorization while paused: state/status/list must not stay normal/ok
        self.cfg_path.write_text(f'allowed_roots = ["{self.outside}"]\n' + base_cfg,
                                 encoding="utf-8")
        self.wait_for(lambda: self.state_of(mid)["authorization"].get("ok") is False
                      and self.state_of(mid)["severity"] == "unknown"
                      and self.state_of(mid)["data_status"] == "unauthorized",
                      timeout=6)
        st = self.state_of(mid)
        self.assertEqual(st["status"], "paused")
        r, sj = self.mon("status", mid, "--json")
        self.assertEqual(sj["severity"], "unknown")
        self.assertEqual(sj["data_status"], "unauthorized")
        r, lj = self.mon("list", "--json")
        item = [x for x in lj["monitors"] if x["monitor_id"] == mid][0]
        self.assertEqual(item["severity"], "unknown")
        self.assertEqual(item["data_status"], "unauthorized")
        # restore auth, then make rules missing while paused -> unknown, not normal
        self.atomic_write(self.cfg_path,
                          f'allowed_roots = ["{self.root}"]\n' + base_cfg)
        self.wait_for(lambda: self.state_of(mid)["authorization"].get("ok") is True
                      and self.state_of(mid)["rules"].get("status") == "ok", timeout=6)
        # fresh observation is still required after the authorization-denied
        # rule generation, so severity is exactly unknown while paused
        self.assertEqual(self.state_of(mid)["severity"], "unknown")
        moved = self.case / "paused_rules.moved.json"
        rules.rename(moved)
        self.wait_for(lambda: self.state_of(mid)["rules"].get("status") == "missing"
                      and self.state_of(mid)["severity"] == "unknown", timeout=6)
        r, sj2 = self.mon("status", mid, "--json")
        self.assertEqual(sj2["severity"], "unknown")
        self.assertEqual(sj2["rules"]["status"], "missing")
        r, rep = self.mon("report", mid, "--full", "--json")
        self.assertEqual(rep["severity"], "unknown")
        self.assertEqual(rep["rules"]["status"], "missing")
        moved.rename(rules)
        self.wait_for(lambda: self.state_of(mid)["rules"].get("status") == "ok",
                      timeout=6)
        self.mon("stop", mid, "--wait", "5", "--json")

    def test_inbox_request_id_path_traversal_rejected(self):
        log = self.case / "f3.log"
        log.write_text("Time = 1.0\n"
                       "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                       encoding="utf-8")
        mid = "m-f3-reqid"
        self.start_mon(mid, log, interval="0.06", report_interval="20")
        self.wait_for(lambda: self.state_of(mid)["checks"] >= 1)
        root = self.state / "monitors" / mid
        spec_path = root / "spec.json"
        state_path = root / "state.json"
        before_spec = spec_path.read_bytes()
        rel_out = os.path.relpath(str(self.outside / "evil"), str(root / "acks"))
        bad_ids = [rel_out, "../spec", "../state", ".", "", "a/b", "..\\x",
                   "x" * 65, "数字", None, True, 123]
        inbox = root / "inbox"
        for i, bad in enumerate(bad_ids):
            req = {"id": bad, "type": "ask", "question": "hello"}
            (inbox / f"mal-{i:02d}.json").write_text(json.dumps(req), encoding="utf-8")
        self.wait_for(lambda: all(p.name.endswith(".done") for p in inbox.iterdir()
                                  if p.name.startswith("mal-")), timeout=8)
        self.assertEqual(spec_path.read_bytes(), before_spec)
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        self.assertEqual(spec["id"], mid)
        stj = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(stj["id"], mid)
        self.assertFalse((self.outside / "evil.json").exists())
        self.assertEqual(self.state_of(mid)["status"], "running")
        # malicious requests produce no replies, only safe invalid-* acks
        self.assertEqual(list((root / "replies").glob("*")), [])
        invalid_acks = list((root / "acks").glob("invalid-*.json"))
        self.assertEqual(len(invalid_acks), len(bad_ids))
        for ap in invalid_acks:
            ack = json.loads(ap.read_text(encoding="utf-8"))
            self.assertFalse(ack["ok"])
            self.assertEqual(ack["error_code"], "INVALID_ARGS")
            self.assertNotIn("request_id", ack)
        # non-dict JSON requests and symlink inbox entries are rejected/quarantined
        victim = self.outside / "inbox_victim.txt"
        victim.write_text("unchanged", encoding="utf-8")
        (inbox / "nul.json").write_text("null", encoding="utf-8")
        (inbox / "arr.json").write_text("[]", encoding="utf-8")
        (inbox / "link.json").symlink_to(victim)
        self.wait_for(lambda: (inbox / "nul.json.done").exists()
                      and (inbox / "arr.json.done").exists()
                      and (inbox / "link.json.symlink.ignored").exists(), timeout=6)
        self.assertEqual(victim.read_text(encoding="utf-8"), "unchanged")
        self.assertEqual(len(list((root / "acks").glob("invalid-*.json"))),
                         len(bad_ids) + 2)
        self.assertEqual(list((root / "replies").glob("*")), [])
        # boundary-safe 64 char id via direct request is accepted
        safe64 = "a" * 64
        (inbox / "valid64.json").write_text(json.dumps({
            "id": safe64, "type": "ask", "question": "status?"}), encoding="utf-8")
        self.wait_for(lambda: (root / "replies" / f"{safe64}.json").is_file(), timeout=6)
        # normal CLI ask still works after rejecting malicious requests
        r, rep = self.mon("ask", mid, "status?", "--wait", "3", "--json")
        self.assertEqual(r.returncode, 0, rep)
        self.assertTrue(rep.get("ok"), rep)
        self.mon("stop", mid, "--wait", "5", "--json")

    def test_multi_source_partial_end_does_not_flush_other_partial(self):
        la = self.case / "f4_a.log"
        lb = self.case / "f4_b.log"
        la.write_bytes(b"Time = 1.0\nEnd")
        lb.write_bytes(b"Time = 1.0\nSolving for p, Initial residual = 0.2")
        mid = "m-f4-partial"
        r, d = self.mon("start", "--id", mid, "--cwd", str(self.case),
                        "--log", str(la), "--log", str(lb),
                        "--interval-s", "0.06", "--report-interval-s", "20",
                        "--control-poll-s", "0.03", "--duration-s", "20")
        self.assertEqual(r.returncode, 0, d)
        self._monitor_cleanup.append((self.state, mid))
        src_a, src_b = str(la.resolve()), str(lb.resolve())
        self.wait_for(lambda: self.state_of(mid)["files"][src_a].get("end_seen") is True
                      and self.state_of(mid)["checks"] >= 1, timeout=6)
        st = self.state_of(mid)
        self.assertTrue(st["files"][src_b].get("partial_b64"))
        self.assertEqual(st["files"][src_b]["line"], 1)
        unterminated = [g for g in st["gaps"]
                        if g["kind"] == "unterminated_tail_processed"]
        self.assertEqual(len(unterminated), 1)
        self.assertNotEqual(unterminated[0].get("source"), src_b)
        self.assertEqual(st["status"], "running")
        # complete source B's line; it must remain one intact line with metrics
        self.append_bytes(lb, ", Final residual = 1e-4, No Iterations = 1\n")
        self.wait_for(lambda: "residual.p.final" in
                      self.state_of(mid)["metrics_by_source"][src_b]["metrics"]
                      and self.state_of(mid)["files"][src_b]["line"] == 2, timeout=6)
        st2 = self.state_of(mid)
        self.assertIn("residual.p.final",
                      st2["metrics_by_source"][src_b]["metrics"])
        self.assertIn("residual.p.initial",
                      st2["metrics_by_source"][src_b]["metrics"])
        self.assertEqual(st2["lines_read_total"], 4)
        self.assertEqual(st2["unparsed_lines_total"], 0)
        self.assertEqual(st2["status"], "running")
        self.assertFalse(st2["end_seen"])
        self.append_bytes(lb, "End\n")
        self.wait_for(lambda: self.state_of(mid)["status"] == "finished", timeout=6)
        self.assertEqual(self.state_of(mid)["final_reason"], "normal_end")

    def test_rule_superseded_semantics_same_definition_restore_and_removed_metric(self):
        def make_rules(path, version, mx):
            self.atomic_write(path, json.dumps({"version": version, "metrics": [{
                "name": "energy", "pattern": r"energy\s*=\s*(?P<value>\S+)",
                "unit": "1", "min": -1.0, "max": mx, "severity": "abnormal"}]}))
        # rule revision with fresh compliant observation -> superseded historical,
        # current severity returns normal and active excludes superseded
        rules = self.case / "f5_rules.json"
        make_rules(rules, "r1", 0.01)
        log = self.case / "f5.log"
        log.write_text("Time = 1.0\n"
                       "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"
                       "energy = 0.8\n", encoding="utf-8")
        mid = "m-f5-superseded"
        self.start_mon(mid, log, "--rules", str(rules), interval="0.06",
                       report_interval="20")
        self.wait_for(lambda: self.state_of(mid)["severity"] == "abnormal")
        st0 = self.state_of(mid)
        self.assertFalse(any(g["kind"] == "rules_changed" for g in st0["gaps"]))
        make_rules(rules, "r2", 1.0)
        self.wait_for(lambda: self.state_of(mid)["rules"].get("version") == "r2"
                      and any(a.get("rule_superseded")
                              for a in self.state_of(mid)["anomalies"]), timeout=6)
        st1 = self.state_of(mid)
        # superseded anomaly is not excluded until a fresh compliant observation
        # exists under the new rule generation; historical abnormal stays effective
        self.assertEqual(st1["severity"], "abnormal")
        self.assertTrue(st1["rules_observation"]["missing_observations"])
        self.append_bytes(log, "energy = 0.8\n")
        self.wait_for(lambda: self.state_of(mid)["severity"] == "normal"
                      and not self.state_of(mid)["rules_observation"]["missing_observations"],
                      timeout=6)
        st2 = self.state_of(mid)
        old = [a for a in st2["anomalies"] if a["kind"] == "rule_violation"]
        self.assertEqual(len(old), 1)
        self.assertTrue(old[0]["rule_superseded"])
        self.assertFalse(old[0]["recovered"])
        r, sj = self.mon("status", mid, "--json")
        self.assertEqual(sj["anomalies_active"], 0)
        self.assertEqual(sj["anomalies_superseded"], 1)
        self.assertEqual(sj["severity"], "normal")
        r, rep = self.mon("report", mid, "--full", "--json")
        self.assertEqual(rep["severity"], "normal")
        self.assertEqual(rep["summary"]["anomalies_active"], 0)
        self.assertEqual(rep["summary"]["anomalies_superseded"], 1)
        self.assertTrue(any(a.get("rule_superseded") for a in rep["anomalies"]))
        self.mon("stop", mid, "--wait", "5", "--json")

        # removing the rule metric must not silently supersede/normalize old violation
        rules2 = self.case / "f5_removed.json"
        make_rules(rules2, "r1", 0.01)
        log2 = self.case / "f5_removed.log"
        log2.write_text("Time = 1.0\n"
                        "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"
                        "energy = 0.8\n", encoding="utf-8")
        mid2 = "m-f5-removed"
        self.start_mon(mid2, log2, "--rules", str(rules2), interval="0.06",
                       report_interval="20")
        self.wait_for(lambda: self.state_of(mid2)["severity"] == "abnormal")
        self.atomic_write(rules2, json.dumps({"version": "empty", "metrics": []}))
        self.wait_for(lambda: self.state_of(mid2)["rules"].get("version") == "empty",
                      timeout=6)
        st3 = self.state_of(mid2)
        self.assertEqual(st3["severity"], "abnormal")
        old2 = [a for a in st3["anomalies"] if a["kind"] == "rule_violation"]
        self.assertEqual(len(old2), 1)
        self.assertFalse(old2[0].get("rule_superseded"))
        self.mon("stop", mid2, "--wait", "5", "--json")

        # missing then restoring identical rule content must not mark real violation
        rules3 = self.case / "f5_restore.json"
        make_rules(rules3, "r1", 0.01)
        original = rules3.read_bytes()
        log3 = self.case / "f5_restore.log"
        log3.write_text("Time = 1.0\n"
                        "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"
                        "energy = 0.8\n", encoding="utf-8")
        mid3 = "m-f5-restore"
        self.start_mon(mid3, log3, "--rules", str(rules3), interval="0.06",
                       report_interval="20")
        self.wait_for(lambda: self.state_of(mid3)["severity"] == "abnormal")
        moved = self.case / "f5_restore.moved.json"
        rules3.rename(moved)
        self.wait_for(lambda: self.state_of(mid3)["rules"].get("status") == "missing",
                      timeout=6)
        self.assertEqual(self.state_of(mid3)["severity"], "abnormal")
        self.atomic_write(rules3, data=original)
        self.wait_for(lambda: self.state_of(mid3)["rules"].get("status") == "ok"
                      and any(g["kind"] == "rules_restored"
                              for g in self.state_of(mid3)["gaps"]), timeout=6)
        st4 = self.state_of(mid3)
        old3 = [a for a in st4["anomalies"] if a["kind"] == "rule_violation"]
        self.assertEqual(len(old3), 1)
        self.assertFalse(old3[0].get("rule_superseded"))
        self.assertEqual(st4["severity"], "abnormal")
        r, sj3 = self.mon("status", mid3, "--json")
        self.assertEqual(sj3["anomalies_active"], 1)
        self.mon("stop", mid3, "--wait", "5", "--json")

        # recovered old violation + definition change + fresh compliant obs -> normal
        rules4 = self.case / "f5_recovered.json"
        make_rules(rules4, "r1", 0.01)
        log4 = self.case / "f5_recovered.log"
        log4.write_text("Time = 1.0\n"
                        "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"
                        "energy = 0.8\n", encoding="utf-8")
        mid4 = "m-f5-recovered-change"
        self.start_mon(mid4, log4, "--rules", str(rules4), "--stop-on-status", "normal",
                       interval="0.06", report_interval="20")
        self.wait_for(lambda: any(a["kind"] == "rule_violation"
                                  for a in self.state_of(mid4)["anomalies"]))
        self.append_bytes(log4, "energy = 0.001\n")
        self.wait_for(lambda: any(a["kind"] == "rule_violation" and a.get("recovered")
                                  for a in self.state_of(mid4)["anomalies"]))
        # historical recovered abnormal keeps severity abnormal, no stop
        self.assertEqual(self.state_of(mid4)["status"], "running")
        self.assertEqual(self.state_of(mid4)["severity"], "abnormal")
        self.atomic_write(rules4, json.dumps({"version": "r2", "metrics": [{
            "name": "energy", "pattern": r"energy\s*=\s*(?P<value>\S+)",
            "unit": "1", "min": -1.0, "max": 1.0, "severity": "abnormal"}]}))
        self.wait_for(lambda: any(a["kind"] == "rule_violation"
                                  and a.get("rule_superseded")
                                  for a in self.state_of(mid4)["anomalies"]), timeout=6)
        self.append_bytes(log4, "energy = 0.8\n")
        self.wait_for(lambda: self.state_of(mid4)["status"] == "stopped", timeout=6)
        st4 = self.state_of(mid4)
        self.assertEqual(st4["final_reason"], "stop_on_status:normal")
        self.assertEqual(st4["severity"], "normal")
        old4 = [a for a in st4["anomalies"] if a["kind"] == "rule_violation"][0]
        self.assertTrue(old4["recovered"])
        self.assertTrue(old4["rule_superseded"])
        r, sj4 = self.mon("status", mid4, "--json")
        self.assertEqual(sj4["anomalies_active"], 0)
        self.assertEqual(sj4["anomalies_superseded"], 1)

        # two-step threshold change then removal/empty metrics cannot normalize
        rules5 = self.case / "f5_chain.json"
        make_rules(rules5, "r1", 0.01)
        log5 = self.case / "f5_chain.log"
        log5.write_text("Time = 1.0\n"
                        "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"
                        "energy = 0.8\n", encoding="utf-8")
        mid5 = "m-f5-chain"
        self.start_mon(mid5, log5, "--rules", str(rules5), interval="0.06",
                       report_interval="20")
        self.wait_for(lambda: self.state_of(mid5)["severity"] == "abnormal")
        self.atomic_write(rules5, json.dumps({"version": "r2", "metrics": [{
            "name": "energy", "pattern": r"energy\s*=\s*(?P<value>\S+)",
            "unit": "1", "min": -1.0, "max": 1.0, "severity": "abnormal"}]}))
        self.wait_for(lambda: self.state_of(mid5)["rules"].get("version") == "r2"
                      and any(a.get("rule_superseded")
                              for a in self.state_of(mid5)["anomalies"]), timeout=6)
        # no fresh observation yet: old severe anomaly still effective/not normal
        st5a = self.state_of(mid5)
        self.assertEqual(st5a["severity"], "abnormal")
        r, sj5a = self.mon("status", mid5, "--json")
        self.assertEqual(sj5a["anomalies_active"], 1)
        self.assertEqual(sj5a["anomalies_superseded"], 0)
        self.atomic_write(rules5, json.dumps({"version": "r3", "metrics": []}))
        self.wait_for(lambda: self.state_of(mid5)["rules"].get("version") == "r3",
                      timeout=6)
        st5 = self.state_of(mid5)
        self.assertEqual(st5["severity"], "abnormal")
        r, sj5 = self.mon("status", mid5, "--json")
        self.assertEqual(sj5["anomalies_active"], 1)
        self.assertEqual(sj5["anomalies_superseded"], 0)
        r, rep5 = self.mon("report", mid5, "--full", "--json")
        self.assertEqual(rep5["severity"], "abnormal")
        self.assertEqual(rep5["summary"]["anomalies_active"], 1)
        self.mon("stop", mid5, "--wait", "5", "--json")

        # fresh observation that is unparseable or non-finite must NOT release
        # the old severe rule_violation from active/severity
        rules7 = self.case / "f5_invalid_fresh.json"
        make_rules(rules7, "r1", 0.01)
        log7 = self.case / "f5_invalid_fresh.log"
        log7.write_text("Time = 1.0\n"
                        "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"
                        "energy = 0.8\n", encoding="utf-8")
        mid7 = "m-f5-invalid-fresh"
        self.start_mon(mid7, log7, "--rules", str(rules7), interval="0.06",
                       report_interval="20")
        self.wait_for(lambda: self.state_of(mid7)["severity"] == "abnormal")
        self.atomic_write(rules7, json.dumps({"version": "r2", "metrics": [{
            "name": "energy", "pattern": r"energy\s*=\s*(?P<value>\S+)",
            "unit": "1", "min": -1.0, "max": 1.0, "severity": "abnormal"}]}))
        self.wait_for(lambda: any(a.get("rule_superseded")
                                  for a in self.state_of(mid7)["anomalies"]), timeout=6)
        self.append_bytes(log7, "energy = not-a-number\n")
        self.wait_for(lambda: any(a["kind"] == "invalid_metric_value"
                                  for a in self.state_of(mid7)["anomalies"]))
        st7 = self.state_of(mid7)
        self.assertEqual(st7["severity"], "abnormal")
        self.assertFalse(st7["rules_observation"]["complete"])
        self.assertTrue(any(m["rule"] == "energy"
                            and m["reason"] == "current_generation_observation_invalid"
                            for m in st7["rules_observation"]["missing_observations"]))
        r, sj7 = self.mon("status", mid7, "--json")
        self.assertEqual(sj7["severity"], "abnormal")
        self.assertEqual(sj7["anomalies_superseded"], 0)
        self.assertGreaterEqual(sj7["active_anomaly_counts"].get("abnormal", 0), 1)
        self.append_bytes(log7, "energy = nan\n")
        self.wait_for(lambda: any(a["kind"] == "non_finite" and a.get("metric") == "energy"
                                  for a in self.state_of(mid7)["anomalies"]), timeout=6)
        st7b = self.state_of(mid7)
        self.assertEqual(st7b["severity"], "critical")
        self.assertFalse(st7b["rules_observation"]["complete"])
        r, sj7b = self.mon("status", mid7, "--json")
        self.assertEqual(sj7b["anomalies_superseded"], 0)
        self.assertGreaterEqual(sj7b["active_anomaly_counts"].get("abnormal", 0), 1)
        self.mon("stop", mid7, "--wait", "5", "--json")

        # multi-rule partial change: unchanged rule old violation not superseded
        rules6 = self.case / "f5_multi.json"
        rules6.write_text(json.dumps({"version": "m1", "metrics": [
            {"name": "energy", "pattern": r"energy\s*=\s*(?P<value>\S+)",
             "unit": "1", "min": -1.0, "max": 0.01, "severity": "abnormal"},
            {"name": "mass", "pattern": r"mass\s*=\s*(?P<value>\S+)",
             "unit": "1", "min": -1.0, "max": 0.01, "severity": "abnormal"}]}),
            encoding="utf-8")
        log6 = self.case / "f5_multi.log"
        log6.write_text("Time = 1.0\n"
                        "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"
                        "energy = 0.8\nmass = 0.001\n", encoding="utf-8")
        mid6 = "m-f5-multi"
        self.start_mon(mid6, log6, "--rules", str(rules6), interval="0.06",
                       report_interval="20")
        self.wait_for(lambda: any(a.get("metric") == "energy"
                                  and a["kind"] == "rule_violation"
                                  for a in self.state_of(mid6)["anomalies"]))
        # change only mass definition (energy definition unchanged)
        self.atomic_write(rules6, json.dumps({"version": "m2", "metrics": [
            {"name": "energy", "pattern": r"energy\s*=\s*(?P<value>\S+)",
             "unit": "1", "min": -1.0, "max": 0.01, "severity": "abnormal"},
            {"name": "mass", "pattern": r"mass\s*=\s*(?P<value>\S+)",
             "unit": "1", "min": -1.0, "max": 2.0, "severity": "abnormal"}]}))
        self.wait_for(lambda: self.state_of(mid6)["rules"].get("version") == "m2",
                      timeout=6)
        self.append_bytes(log6, "energy = 0.001\nmass = 0.001\n")
        self.wait_for(lambda: not self.state_of(mid6)["rules_observation"]["missing_observations"],
                      timeout=6)
        st6 = self.state_of(mid6)
        old6 = [a for a in st6["anomalies"] if a["kind"] == "rule_violation"][0]
        self.assertFalse(old6.get("rule_superseded"))
        self.assertEqual(st6["severity"], "abnormal")
        r, sj6 = self.mon("status", mid6, "--json")
        self.assertEqual(sj6["anomalies_active"], 1)
        self.mon("stop", mid6, "--wait", "5", "--json")

    def test_legacy_state_missing_definition_fingerprint_version_only_upgrade(self):
        rules = self.case / "legacy_rules.json"
        rules.write_text(json.dumps({"version": "r1", "metrics": [{
            "name": "energy", "pattern": r"energy\s*=\s*(?P<value>\S+)",
            "unit": "1", "min": -1.0, "max": 0.01, "severity": "abnormal"}]}),
            encoding="utf-8")
        log = self.case / "legacy.log"
        log.write_text("Time = 1.0\n"
                       "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"
                       "energy = 0.8\n", encoding="utf-8")
        mid = "m-legacy-state"
        self.start_mon(mid, log, "--rules", str(rules), interval="0.06",
                       report_interval="20")
        self.wait_for(lambda: self.state_of(mid)["severity"] == "abnormal")
        st_path = self.state / "monitors" / mid / "state.json"
        st = json.loads(st_path.read_text(encoding="utf-8"))
        os.kill(int(st["daemon_pid"]), signal.SIGKILL)
        time.sleep(0.12)
        for container in (st.get("rules") or {}, (st.get("rules") or {}).get("last_known") or {}):
            if isinstance(container, dict):
                container.pop("definition_sha256", None)
                container.pop("rule_definitions", None)
        st["daemon_pid"] = None
        self.atomic_write(st_path, json.dumps(st))
        # version-only rule change before the first refresh after recovery
        self.atomic_write(rules, json.dumps({"version": "r2", "metrics": [{
            "name": "energy", "pattern": r"energy\s*=\s*(?P<value>\S+)",
            "unit": "1", "min": -1.0, "max": 0.01, "severity": "abnormal"}]}))
        r, rec = self.mon("recover", mid, "--json")
        self.assertEqual(r.returncode, 0, rec)
        self.wait_for(lambda: self.state_of(mid)["checks"] >= 1
                      and self.state_of(mid)["rules"].get("version") == "r2", timeout=8)
        st2 = self.state_of(mid)
        old = [a for a in st2["anomalies"] if a["kind"] == "rule_violation"][0]
        self.assertFalse(old.get("rule_superseded"))
        self.assertEqual(st2["severity"], "abnormal")
        self.append_bytes(log, "energy = 0.001\n")
        self.wait_for(lambda: not self.state_of(mid)["rules_observation"]["missing_observations"],
                      timeout=6)
        st3 = self.state_of(mid)
        old3 = [a for a in st3["anomalies"] if a["kind"] == "rule_violation"][0]
        self.assertFalse(old3.get("rule_superseded"))
        self.assertEqual(st3["severity"], "abnormal")
        r, sj = self.mon("status", mid, "--json")
        self.assertEqual(sj["anomalies_active"], 1)
        self.assertEqual(sj["anomalies_superseded"], 0)
        self.mon("stop", mid, "--wait", "5", "--json")

    def test_multi_source_anomaly_context_aggregate_by_unit_and_top_time(self):
        src_b_content = "FOAM FATAL ERROR: boom in source b\n"
        src_a_content = ("Time = 5.0\nIteration = 42\nStarting time loop\n"
                         "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n")
        for name, order in (("a_first", "ab"), ("b_first", "ba")):
            with self.subTest(order=name):
                la = self.case / f"ctx_a_{name}.log"
                lb = self.case / f"ctx_b_{name}.log"
                la.write_text(src_a_content, encoding="utf-8")
                lb.write_text(src_b_content, encoding="utf-8")
                mid = f"m-ctx-{name}"
                r, d = self.mon("start", "--id", mid, "--cwd", str(self.case),
                                "--log", str(la if order == "ab" else lb),
                                "--log", str(lb if order == "ab" else la),
                                "--interval-s", "0.06", "--report-interval-s", "20",
                                "--control-poll-s", "0.03", "--duration-s", "20")
                self.assertEqual(r.returncode, 0, d)
                self._monitor_cleanup.append((self.state, mid))
                self.wait_for(lambda: any(a["kind"] == "fatal_error"
                                          for a in self.state_of(mid)["anomalies"]))
                st = self.state_of(mid)
                fatal = [a for a in st["anomalies"]
                         if a["kind"] == "fatal_error"][0]
                self.assertEqual(fatal["source"], str(lb.resolve()))
                self.assertIsNone(fatal["physical_time"])
                self.assertIsNone(fatal["iteration"])
                self.assertIsNone(fatal["phase"])
                sa = st["source_states"][str(la.resolve())]
                sb = st["source_states"][str(lb.resolve())]
                self.assertEqual(sa["physical_time"], 5.0)
                self.assertEqual(sa["iteration"], 42)
                self.assertEqual(sa["phase"], "time_loop")
                self.assertIsNone(sb["physical_time"])
                self.assertIsNone(st["physical_time"])
                self.assertIsNone(st["iteration"])
                self.assertIsNone(st["phase"])
                r, rep = self.mon("report", mid, "--full", "--json")
                self.assertIsNone(rep["simulation"]["physical_time"])
                self.mon("stop", mid, "--wait", "5", "--json")

        # aggregate by_unit across sources + per-source preservation
        rules = self.case / "agg_rules.json"
        rules.write_text(json.dumps({"version": "agg", "metrics": [{
            "name": "energy", "pattern": r"energy\s*=\s*(?P<value>\S+)",
            "unit": "1", "min": -100, "max": 100, "severity": "abnormal"}]}),
            encoding="utf-8")
        la2 = self.case / "agg_a.log"
        lb2 = self.case / "agg_b.log"
        hdr = "Time = 1.0\nSolving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n"
        la2.write_text(hdr + "rank0 energy = 0.001 rank1 energy = 0.002\n", encoding="utf-8")
        lb2.write_text(hdr + "rank0 energy = 0.003 rank1 energy = 0.004\n", encoding="utf-8")
        mid2 = "m-agg-byunit"
        r, d = self.mon("start", "--id", mid2, "--cwd", str(self.case),
                        "--log", str(la2), "--log", str(lb2), "--rules", str(rules),
                        "--interval-s", "0.06", "--report-interval-s", "20",
                        "--control-poll-s", "0.03", "--duration-s", "20")
        self.assertEqual(r.returncode, 0, d)
        self._monitor_cleanup.append((self.state, mid2))
        src_a, src_b = str(la2.resolve()), str(lb2.resolve())
        self.wait_for(lambda: self.state_of(mid2)["metrics_by_source"][src_a]["metrics"]["energy"]["by_unit"].get("rank1", {}).get("count") == 1
                      and self.state_of(mid2)["metrics_by_source"][src_b]["metrics"]["energy"]["by_unit"].get("rank1", {}).get("count") == 1)
        st2 = self.state_of(mid2)
        agg = st2["metrics"]["energy"]
        self.assertEqual(agg["count"], 4)
        self.assertEqual(agg["min"], 0.001)
        self.assertEqual(agg["max"], 0.004)
        self.assertEqual(agg["last"], 0.004)
        bu = agg["by_unit"]
        self.assertEqual(bu["rank0"]["count"], 2)
        self.assertEqual(bu["rank0"]["min"], 0.001)
        self.assertEqual(bu["rank0"]["max"], 0.003)
        self.assertEqual(bu["rank0"]["last"], 0.003)
        self.assertEqual(bu["rank1"]["count"], 2)
        self.assertEqual(bu["rank1"]["min"], 0.002)
        self.assertEqual(bu["rank1"]["max"], 0.004)
        self.assertEqual(bu["rank1"]["last"], 0.004)
        self.assertEqual(sorted(bu["rank0"]["by_source"].keys()), [src_a, src_b])
        self.assertEqual(bu["rank1"]["by_source"][src_b]["last"], 0.004)
        self.assertEqual(st2["metrics_by_source"][src_a]["metrics"]["energy"]["by_unit"]["rank0"]["last"], 0.001)
        self.assertEqual(st2["metrics_by_source"][src_b]["metrics"]["energy"]["by_unit"]["rank0"]["last"], 0.003)
        # aggregated derived metadata is recomputed, not copied from first source
        self.assertEqual(agg["source"], "multi")
        self.assertAlmostEqual(agg["last_to_first_ratio"], 4.0, places=6)
        self.assertEqual(agg["trend"], "increasing")
        self.assertFalse(agg["non_monotonic"])
        self.assertEqual(agg["unchanged_samples"], 0)
        self.assertEqual(bu["rank0"]["source"], "multi")
        self.assertEqual([r.get("value") for r in agg["recent"]],
                         [0.001, 0.002, 0.003, 0.004])
        self.assertEqual(bu["rank0"]["trend"], "increasing")
        self.assertEqual([r.get("value") for r in bu["rank1"]["recent"]],
                         [0.002, 0.004])
        r, rep = self.mon("report", mid2, "--full", "--json")
        self.assertEqual(rep["metrics"]["energy"]["by_unit"]["rank0"]["count"], 2)
        self.assertEqual(rep["metrics"]["energy"]["by_unit"]["rank1"]["max"], 0.004)
        # equal trailing samples: unchanged_samples counts tail-consecutive equals
        self.append_bytes(lb2, "rank0 energy = 0.004 rank1 energy = 0.004\n")
        self.wait_for(lambda: self.state_of(mid2)["metrics"]["energy"].get("count") == 6,
                      timeout=6)
        agg2 = self.state_of(mid2)["metrics"]["energy"]
        self.assertEqual(agg2["unchanged_samples"], 2)
        self.assertFalse(agg2["non_monotonic"])
        self.mon("stop", mid2, "--wait", "5", "--json")

    def test_single_match_by_unit_default_and_time_nan_recovery(self):
        rules = self.case / "single_rules.json"
        rules.write_text(json.dumps({"version": "s1", "metrics": [{
            "name": "energy", "pattern": r"energy\s*=\s*(?P<value>\S+)",
            "unit": "1", "min": -100, "max": 100, "severity": "abnormal"}]}),
            encoding="utf-8")
        log = self.case / "single.log"
        log.write_text("energy = 0.001\n  energy = 0.002\nprefix energy = 0.003\n"
                       "energy = 0.004\n", encoding="utf-8")
        mid = "m-single-byunit"
        self.start_mon(mid, log, "--rules", str(rules), interval="0.06",
                       report_interval="20")
        self.wait_for(lambda: self.state_of(mid)["metrics"].get("energy", {}).get("count") == 4)
        m = self.state_of(mid)["metrics"]["energy"]
        self.assertEqual(list(m["by_unit"].keys()), ["default"])
        self.assertEqual(m["by_unit"]["default"]["count"], 4)
        self.assertEqual(m["min"], 0.001)
        self.assertEqual(m["max"], 0.004)
        self.mon("stop", mid, "--wait", "5", "--json")

        log2 = self.case / "time_nan.log"
        log2.write_text("Time = 1.0\nTime = nan\nTime = 2.0\n"
                        "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                        encoding="utf-8")
        mid2 = "m-time-nan"
        self.start_mon(mid2, log2, interval="0.06", report_interval="20")
        self.wait_for(lambda: self.state_of(mid2)["physical_time"] == 2.0
                      and any(a.get("kind") == "non_finite"
                              and a.get("recovered")
                              for a in self.state_of(mid2)["anomalies"]))
        st2 = self.state_of(mid2)
        nf = [a for a in st2["anomalies"] if a.get("kind") == "non_finite"
              and a.get("metric") == "physical_time"][0]
        self.assertTrue(nf["recovered"])
        self.assertEqual(nf["recovered_line"], 3)
        self.assertEqual(nf["recovered_value"], 2.0)
        self.assertEqual(st2["severity"], "critical")
        r, sj = self.mon("status", mid2, "--json")
        self.assertEqual(sj["anomalies_active"], 0)
        self.mon("stop", mid2, "--wait", "5", "--json")

        # multi-source Time NaN isolation: other source's finite Time cannot recover it
        log3a = self.case / "time_nan_a.log"
        log3b = self.case / "time_nan_b.log"
        log3a.write_text("Time = 1.0\nTime = nan\n", encoding="utf-8")
        log3b.write_text("Time = 3.0\n"
                         "Solving for p, Initial residual = 0.2, Final residual = 1e-4, No Iterations = 1\n",
                         encoding="utf-8")
        mid3 = "m-time-nan-multi"
        r, d = self.mon("start", "--id", mid3, "--cwd", str(self.case),
                        "--log", str(log3a), "--log", str(log3b),
                        "--interval-s", "0.06", "--report-interval-s", "20",
                        "--control-poll-s", "0.03", "--duration-s", "20")
        self.assertEqual(r.returncode, 0, d)
        self._monitor_cleanup.append((self.state, mid3))
        src_a, src_b = str(log3a.resolve()), str(log3b.resolve())
        self.wait_for(lambda: any(a.get("kind") == "non_finite"
                                  for a in self.state_of(mid3)["anomalies"])
                      and self.state_of(mid3)["source_states"][src_b]["physical_time"] == 3.0)
        st3 = self.state_of(mid3)
        nf3 = [a for a in st3["anomalies"] if a.get("kind") == "non_finite"][0]
        self.assertFalse(nf3.get("recovered"))
        self.assertEqual(nf3["source"], src_a)
        self.assertEqual(st3["source_states"][src_a]["physical_time"], 1.0)
        self.assertEqual(st3["source_states"][src_b]["physical_time"], 3.0)
        self.assertNotEqual(st3["source_states"][src_a]["physical_time"], 3.0)
        self.assertIsNone(st3["physical_time"])
        self.mon("stop", mid3, "--wait", "5", "--json")

    def test_general_research_workflows_offline_contracts(self):
        # Orchestration-level workflow checks with fake CLI only; this does NOT
        # validate real model reasoning quality (documented separately).
        lit = self.root / "literature"
        theory = self.root / "theory"
        code = self.root / "solver_src"
        data = self.root / "data"
        for d in (lit, theory, code, data):
            d.mkdir()
        (lit / "paper_a.txt").write_text("Reported efficiency 0.81 at 300 K; conflicting note 0.74.\n",
                                         encoding="utf-8")
        (theory / "derivation.md").write_text("Premise: steady conservation; check dimensions.\n",
                                              encoding="utf-8")
        (code / "solver.py").write_text("def flux(x):\n    return 2.0 * x\n", encoding="utf-8")
        (theory / "dimensions.md").write_text(
            "Check dimensions: E = m c^2 / t (wrong) vs E = m c^2.\n", encoding="utf-8")
        (data / "measurements.csv").write_text("id,value,unit\n1,0.81,1\n2,,1\n", encoding="utf-8")
        (self.root / "project").mkdir()
        (self.root / "project" / "notes.txt").write_text("draft v1; duplicate copy\n", encoding="utf-8")
        prompts = [
            (lit, "比较本地文献中的冲突数值，列出来源、页码/行号与适用条件；只读。", None),
            (theory, "纯理论任务：检查守恒推导前提与量纲，给出可复算步骤；只读。", None),
            (code, "跨文件算法追踪：解释 flux 的定义与单位，给出文件:行号；只读。", None),
            (data, "数据质量检查：找出缺失样本，报告字段/行号/单位；只读。", None),
            (data, "实验设计审查：列出因素、对照、混淆与可区分预测；只读。", None),
            (lit, "论文审稿：核对稿件主张与证据链，定位页码/章节/图号并保留反例；只读。", None),
            (lit, "竞争性假设：至少列出两个可区分解释及判别证据；只读。", None),
            (self.root / "project", "项目整理：只读盘点权威文件、重复副本与未覆盖项，不移动文件。", None),
            (theory, "量纲检查：逐项检查 E = m c^2 / t 的量纲错误；只读。", None),
        ]
        sessions = []
        for d, task, extra in prompts:
            r = self.run_cw(["run", "--cwd", str(d), "--caller", "workflow", task] )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            dj = self.parse(r)
            self.assertTrue(dj["ok"], dj)
            self.assertEqual(dj["cwd"], str(d.resolve()))
            self.assertEqual(dj["add_dirs"], [])
            entries = self.fake_entries()
            self.assertEqual(entries[-1]["prompt"], task)
            self.assertEqual(entries[-1]["tools"], ["Read", "Grep", "Glob"])
            sessions.append(dj["session_id"])
        # Pure theory still requires a legal allowed cwd.
        r_denied = self.run_cw(["run", "--cwd", str(self.outside), "--caller", "workflow",
                                "纯理论任务：无需检查目录，但 cwd 必须合法；只读。"])
        self.assertEqual(r_denied.returncode, 2)
        self.assertEqual(self.parse(r_denied)["error_code"], "CWD_NOT_ALLOWED")
        # cross-directory read-only continuation and multi-turn follow-up
        r = self.run_cw(["run", "--cwd", str(theory), "--add-dir", str(code),
                         "--caller", "workflow", "独立审稿视角：结合 theory 与 solver_src 提出反例与遗漏；只读。"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = self.parse(r)
        self.assertEqual(d["add_dirs"], [str(code.resolve())])
        self.assertEqual(self.fake_entries()[-1]["add_dirs"], [str(code.resolve())])
        sid = d["session_id"]
        r2 = self.run_cw(["resume", sid, "--caller", "workflow", "追问 1：复核冲突证据并给出可检验预测；只读。"])
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertTrue(self.parse(r2)["ok"])
        # monitor with non-CFD custom metric log and missing-data contrast
        log = data / "reactor.log"
        log.write_text("cycle = 1\ntemperature = 310\npressure_error = 0.002\n", encoding="utf-8")
        rules = data / "non_cfd_rules.json"
        rules.write_text(json.dumps({"version": "lab-1", "metrics": [
            {"name": "temperature", "pattern": r"temperature\s*=\s*(?P<value>\S+)",
             "unit": "K", "severity": "abnormal"},
            {"name": "pressure_error", "pattern": r"pressure_error\s*=\s*(?P<value>\S+)",
             "unit": "1", "min": 0, "max": 0.01, "severity": "abnormal"}]}),
            encoding="utf-8")
        mid = "m-non-cfd"
        self.start_mon(mid, log, "--rules", str(rules), interval="0.06")
        self.wait_for(lambda: self.state_of(mid)["rules"].get("status") == "ok"
                      and self.state_of(mid)["severity"] == "normal")
        self.append_bytes(log, "cycle = 2\npressure_error = 0.5\n")
        self.wait_for(lambda: any(a["metric"] == "pressure_error"
                                  for a in self.state_of(mid)["anomalies"]))
        st = self.state_of(mid)
        self.assertEqual(st["severity"], "abnormal")
        self.assertTrue(any(a["unit"] == "1" and a["last_value"] == 0.5
                            for a in st["anomalies"]))
        self.mon("stop", mid, "--wait", "5", "--json")
        # missing required metric in non-CFD context -> unknown, not normal
        log_missing = data / "reactor_missing.log"
        log_missing.write_text("cycle = 1\ntemperature = 310\n", encoding="utf-8")
        mid2 = "m-non-cfd-missing"
        self.start_mon(mid2, log_missing, "--rules", str(rules), interval="0.06")
        self.wait_for(lambda: self.state_of(mid2)["rules"].get("status") == "ok"
                      and self.state_of(mid2)["severity"] == "unknown")
        r, rep = self.mon("report", mid2, "--full", "--json")
        self.assertEqual(rep["severity"], "unknown")
        self.assertIn("pressure_error", rep["coupling"]["unavailable_rule_metrics"])
        self.mon("stop", mid2, "--wait", "5", "--json")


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
        self.assertEqual(names["skill_references"], "PASS")
        self.assertEqual(names["codex_openai_yaml"], "PASS")
        self.assertEqual(d["version"], "1.4.0")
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

    def test_doctor_reference_consistency_and_missing_reference(self):
        self.make_skills()
        r = self.run_cw(["doctor", "--no-probe", "--json"])
        d = json.loads(r.stdout)
        names = {c["name"]: c["status"] for c in d["checks"]}
        self.assertEqual(names["skill_references"], "PASS")
        self.assertEqual(d["overall"], "PASS")
        # reference copies differ across the two deployed sides
        ref = self.home / ".claude/skills/claude-worker/references/research-workflows.md"
        original = ref.read_bytes()
        ref.write_bytes(original + b"\nextra\n")
        r2 = self.run_cw(["doctor", "--no-probe", "--json"])
        d2 = json.loads(r2.stdout)
        rc2 = [c for c in d2["checks"] if c["name"] == "skill_references"][0]
        self.assertEqual(rc2["status"], "WARN")
        self.assertIn("differ", rc2["message"])
        self.assertEqual(d2["overall"], "WARN")
        ref.write_bytes(original)
        # missing reference copy is reported, not silently accepted
        ref.unlink()
        r3 = self.run_cw(["doctor", "--no-probe", "--json"])
        d3 = json.loads(r3.stdout)
        rc3 = [c for c in d3["checks"] if c["name"] == "skill_references"][0]
        self.assertEqual(rc3["status"], "WARN")
        self.assertIn("missing reference", rc3["message"])
        # skill text not referencing a deployed reference file is also flagged
        self.make_skills()
        sk = self.home / ".agents/skills/claude-worker/SKILL.md"
        sk.write_text(sk.read_text(encoding="utf-8").replace(
            "references/cfd-monitoring.md", "references/removed.md"),
            encoding="utf-8")
        r4 = self.run_cw(["doctor", "--no-probe", "--json"])
        d4 = json.loads(r4.stdout)
        rc4 = [c for c in d4["checks"] if c["name"] == "skill_references"][0]
        self.assertEqual(rc4["status"], "WARN")
        self.assertIn("does not reference cfd-monitoring.md", rc4["message"])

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

    def _discoverable_fake_bin(self):
        bindir = self.home / "bin"
        bindir.mkdir()
        claude = bindir / "claude"
        claude.write_text(FAKE.read_text(encoding="utf-8"), encoding="utf-8")
        claude.chmod(0o755)
        os.symlink(sys.executable, str(bindir / "python3"))
        return bindir

    @staticmethod
    def _strict_json(text):
        def bad(x):
            raise ValueError(f"non-finite JSON constant: {x}")
        return json.loads(text, parse_constant=bad)

    def _probe_entries(self):
        return [e for e in self.fake_entries()
                if "-p" in e.get("argv", []) or "--print" in e.get("argv", [])]

    def test_doctor_invalid_config_skips_probe(self):
        self.make_skills()
        bindir = self._discoverable_fake_bin()
        base = f'allowed_roots = ["{self.root}"]\n'
        configs = {
            "unknown_key": base + "unknown_option = 1\n",
            "duplicate_key": base + "total_timeout_s = 5\ntotal_timeout_s = 6\n",
            "invalid_bool": base + 'allow_write = "false"\n',
            "invalid_number_type": base + 'total_timeout_s = "5"\n',
            "nan": base + "total_timeout_s = nan\n",
            "overflow": base + "total_timeout_s = 1.0e999\n",
            "invalid_directory": 'allowed_roots = ["relative/path"]\n',
        }
        for name, text in configs.items():
            with self.subTest(config=name):
                self.cfg_path.write_text(text, encoding="utf-8")
                st = self.home / f"state_doc_invalid_{name}"
                env = {"PATH": str(bindir), "CLAUDE_WORKER_STATE_DIR": str(st)}
                r = self.run_cw(["doctor", "--json"], env_extra=env)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                d = self._strict_json(r.stdout)
                self.assertEqual(d["overall"], "FAIL")
                checks = {c["name"]: c for c in d["checks"]}
                self.assertEqual(checks["config"]["status"], "FAIL")
                self.assertTrue(checks["config"]["message"])
                self.assertIn(checks["python"]["status"], ("PASS",))
                self.assertNotEqual(checks["probe"]["status"], "PASS")
                self.assertIn("skipped", checks["probe"]["message"])
                self.assertIn("invalid config", checks["probe"]["message"])
                self.assertNotIn("probe", d)
                self.assertNotIn("model", checks)
                self.assertEqual(checks.get("skill_consistency", {}).get("status"), "PASS")
                self.assertEqual(checks.get("codex_openai_yaml", {}).get("status"), "PASS")
                self.assertEqual(self.fake_entries(), [])
                self.assertFalse(st.exists())

                r_txt = self.run_cw(["doctor"], env_extra=env)
                self.assertEqual(r_txt.returncode, 1, r_txt.stdout + r_txt.stderr)
                self.assertIn("FAIL config:", r_txt.stdout)
                self.assertIn("skipped: invalid config", r_txt.stdout)
                self.assertIn("doctor: FAIL", r_txt.stdout)
                self.assertEqual(self.fake_entries(), [])
                self.assertFalse(st.exists())

    def test_doctor_invalid_config_no_probe_mode(self):
        self.make_skills()
        bindir = self._discoverable_fake_bin()
        self.cfg_path.write_text(
            f'allowed_roots = ["{self.root}"]\ntotal_timeout_s = nan\n', encoding="utf-8")
        st = self.home / "state_invalid_no_probe"
        env = {"PATH": str(bindir), "CLAUDE_WORKER_STATE_DIR": str(st)}
        r = self.run_cw(["doctor", "--no-probe", "--json"], env_extra=env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        d = self._strict_json(r.stdout)
        self.assertEqual(d["overall"], "FAIL")
        checks = {c["name"]: c for c in d["checks"]}
        self.assertEqual(checks["config"]["status"], "FAIL")
        self.assertIn("total_timeout_s", checks["config"]["message"])
        self.assertIn("skipped: invalid config", checks["probe"]["message"])
        self.assertNotEqual(checks["probe"]["status"], "PASS")
        self.assertNotIn("probe", d)
        self.assertEqual(self.fake_entries(), [])
        self.assertFalse(st.exists())
        r_txt = self.run_cw(["doctor", "--no-probe"], env_extra=env)
        self.assertEqual(r_txt.returncode, 1)
        self.assertIn("FAIL config:", r_txt.stdout)
        self.assertIn("skipped: invalid config", r_txt.stdout)
        self.assertIn("doctor: FAIL", r_txt.stdout)
        self.assertNotIn("doctor: PASS", r_txt.stdout)

    def test_doctor_valid_config_probe_behavior(self):
        self.make_skills()
        bindir = self._discoverable_fake_bin()
        self.write_config(text=f'allowed_roots = ["{self.root}"]\n')
        env = {"PATH": str(bindir)}
        r = self.run_cw(["doctor", "--json"], env_extra=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = self._strict_json(r.stdout)
        self.assertEqual(d["overall"], "PASS")
        checks = {c["name"]: c for c in d["checks"]}
        self.assertEqual(checks["config"]["status"], "PASS")
        self.assertEqual(checks["binary"]["status"], "PASS")
        self.assertIn(str(bindir / "claude"), checks["binary"]["message"])
        self.assertEqual(checks["cli_flags"]["status"], "PASS")
        self.assertEqual(checks["probe"]["status"], "PASS")
        self.assertEqual(d["probe"]["status"], "PASS")
        self.assertEqual(d["probe"]["model"], "fake-model")
        probes = self._probe_entries()
        self.assertEqual(len(probes), 1)
        self.assertEqual(probes[0]["tools"], [])
        self.assertIn("--no-session-persistence", probes[0]["argv"])
        r2 = self.run_cw(["doctor", "--no-probe", "--json"], env_extra=env)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        d2 = self._strict_json(r2.stdout)
        self.assertEqual(d2["overall"], "PASS")
        checks2 = {c["name"]: c for c in d2["checks"]}
        self.assertEqual(checks2["probe"]["status"], "PASS")
        self.assertIn("skipped", checks2["probe"]["message"])
        self.assertIn("--no-probe", checks2["probe"]["message"])
        self.assertNotIn("probe", d2)
        self.assertEqual(len(self._probe_entries()), 1)
        for entry in self.fake_entries():
            if entry not in probes:
                self.assertIn(entry.get("mode"), ("version", "help"))

    def test_doctor_invalid_config_state_side_effects(self):
        bindir = self._discoverable_fake_bin()
        self.cfg_path.write_text(
            f'allowed_roots = ["{self.root}"]\ntotal_timeout_s = 1.0e999\n',
            encoding="utf-8")
        missing = self.home / "state_missing_invalid"
        env = {"PATH": str(bindir), "CLAUDE_WORKER_STATE_DIR": str(missing)}
        r = self.run_cw(["doctor", "--json"], env_extra=env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertFalse(missing.exists())
        self.assertEqual(self.fake_entries(), [])

        st = self.home / "state_existing_invalid"
        (st / "events").mkdir(parents=True)
        (st / "transcripts").mkdir()
        (st / "sessions").mkdir()
        (st / "locks").mkdir()
        (st / "slots").mkdir()
        os.chmod(st, 0o755)
        os.chmod(st / "events", 0o755)
        (st / "calls.jsonl").write_text('{"old": true}\n', encoding="utf-8")
        (st / "events" / "old.jsonl").write_text('{"type": "result"}\n', encoding="utf-8")
        (st / "sessions" / "old.json").write_text('{"original_cwd": "/tmp"}\n',
                                                  encoding="utf-8")
        (st / "transcripts" / "old.html").write_text("<html></html>", encoding="utf-8")
        for p in (st / "calls.jsonl", st / "events" / "old.jsonl",
                  st / "sessions" / "old.json", st / "transcripts" / "old.html"):
            os.chmod(p, 0o644)

        def snapshot(root):
            items = {}

            def rec(p):
                s = os.lstat(p)
                if stat.S_ISLNK(s.st_mode):
                    items[str(p)] = ("link", os.readlink(p), s.st_mtime_ns, s.st_ctime_ns)
                elif stat.S_ISDIR(s.st_mode):
                    items[str(p)] = ("dir", stat.S_IMODE(s.st_mode),
                                     s.st_mtime_ns, s.st_ctime_ns)
                    for n in sorted(os.listdir(p)):
                        rec(os.path.join(p, n))
                else:
                    items[str(p)] = ("file", stat.S_IMODE(s.st_mode),
                                     s.st_mtime_ns, s.st_ctime_ns,
                                     Path(p).read_bytes())

            rec(str(root))
            return items

        before = snapshot(st)
        env_existing = {"PATH": str(bindir), "CLAUDE_WORKER_STATE_DIR": str(st)}
        r = self.run_cw(["doctor", "--json"], env_extra=env_existing)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.fake_entries(), [])
        self.assertEqual(snapshot(st), before)
        r_txt = self.run_cw(["doctor", "--no-probe"], env_extra=env_existing)
        self.assertEqual(r_txt.returncode, 1)
        self.assertEqual(snapshot(st), before)
        self.assertEqual(self.fake_entries(), [])

    def test_invalid_utf8_config_rejected(self):
        self.make_skills()
        bindir = self._discoverable_fake_bin()
        badcfg = self.home / "bad_utf8.toml"
        badcfg.write_bytes(b'allowed_roots = ["\xff\xfe"]\n')
        st = self.home / "state_bad_utf8"
        env = {"CLAUDE_WORKER_STATE_DIR": str(st),
               "CLAUDE_WORKER_CONFIG": str(badcfg)}
        r = self.run_cw(["run", "--dry-run", "--cwd", str(self.dirA), "x"],
                        env_extra=env)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        d = self._strict_json(r.stdout)
        self.assertFalse(d["ok"])
        self.assertTrue(d["is_error"])
        self.assertEqual(d["error_code"], "INVALID_CONFIG")
        self.assertIn("UTF-8", d["error"])
        self.assertTrue(d["dry_run"])
        self.assertEqual(self.fake_entries(), [])
        self.assertFalse(st.exists())

        denv = {"PATH": str(bindir), "CLAUDE_WORKER_STATE_DIR": str(st),
                "CLAUDE_WORKER_CONFIG": str(badcfg)}
        rd = self.run_cw(["doctor", "--json"], env_extra=denv)
        self.assertEqual(rd.returncode, 1, rd.stdout + rd.stderr)
        dd = self._strict_json(rd.stdout)
        self.assertEqual(dd["overall"], "FAIL")
        checks = {c["name"]: c for c in dd["checks"]}
        self.assertEqual(checks["config"]["status"], "FAIL")
        self.assertIn("UTF-8", checks["config"]["message"])
        self.assertIn("skipped: invalid config", checks["probe"]["message"])
        self.assertNotIn("probe", dd)
        self.assertNotIn("model", checks)
        self.assertEqual(self.fake_entries(), [])
        self.assertFalse(st.exists())
        rtxt = self.run_cw(["doctor"], env_extra=denv)
        self.assertEqual(rtxt.returncode, 1)
        self.assertIn("FAIL config:", rtxt.stdout)
        self.assertIn("skipped: invalid config", rtxt.stdout)
        self.assertEqual(self.fake_entries(), [])
        self.assertFalse(st.exists())

        ex = self.home / "state_bad_utf8_existing"
        ex.mkdir()
        (ex / "calls.jsonl").write_text('{"keep": 1}\n', encoding="utf-8")
        os.chmod(ex, 0o755)
        os.chmod(ex / "calls.jsonl", 0o644)

        def snap():
            return {str(p): (p.stat().st_mode, p.stat().st_mtime_ns,
                             p.stat().st_ctime_ns,
                             p.read_bytes() if p.is_file() else None)
                    for p in (ex, ex / "calls.jsonl")}

        before = snap()
        denv_ex = {"PATH": str(bindir), "CLAUDE_WORKER_STATE_DIR": str(ex),
                   "CLAUDE_WORKER_CONFIG": str(badcfg)}
        r_ex = self.run_cw(["doctor", "--json"], env_extra=denv_ex)
        self.assertEqual(r_ex.returncode, 1)
        self.assertEqual(snap(), before)
        self.assertEqual(self.fake_entries(), [])

    def test_invalid_allowed_roots_skips_probe_and_state(self):
        self.make_skills()
        bindir = self._discoverable_fake_bin()
        notdir = self.root / "not-a-dir.txt"
        notdir.write_text("x", encoding="utf-8")
        cases = {
            "missing": 'allowed_roots = ["/no/such/cw126/root"]\n',
            "file": f'allowed_roots = ["{notdir}"]\n',
            "mixed": f'allowed_roots = ["{self.root}", "/no/such/cw126/mixed"]\n',
        }

        def probe_entries():
            return [e for e in self.fake_entries()
                    if "-p" in e.get("argv", []) or "--print" in e.get("argv", [])]

        for name, text in cases.items():
            with self.subTest(case=name):
                self.cfg_path.write_text(text, encoding="utf-8")
                st = self.home / f"state_roots_{name}"
                if self.fake_log.exists():
                    self.fake_log.unlink()
                env = {"PATH": str(bindir), "CLAUDE_WORKER_STATE_DIR": str(st)}
                r = self.run_cw(["doctor", "--json"], env_extra=env)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                d = self._strict_json(r.stdout)
                self.assertEqual(d["overall"], "FAIL")
                checks = {c["name"]: c for c in d["checks"]}
                self.assertEqual(checks["config"]["status"], "PASS")
                self.assertEqual(checks["allowed_roots"]["status"], "FAIL")
                self.assertIn("skipped: invalid allowed_roots",
                              checks["probe"]["message"])
                self.assertNotEqual(checks["probe"]["status"], "PASS")
                self.assertIn("no state changes",
                              checks["state_permissions"]["message"])
                self.assertNotIn("probe", d)
                self.assertEqual(probe_entries(), [])
                self.assertFalse(st.exists())
                if name == "missing":
                    self.assertIn("/no/such/cw126/root",
                                  checks["allowed_roots"]["message"])
                if name == "file":
                    self.assertIn(str(notdir), checks["allowed_roots"]["message"])
                    self.assertIn("not a directory",
                                  checks["allowed_roots"]["message"])
                rt = self.run_cw(["doctor", "--no-probe"], env_extra=env)
                self.assertEqual(rt.returncode, 1)
                self.assertIn("FAIL allowed_roots:", rt.stdout)
                self.assertIn("skipped: invalid allowed_roots", rt.stdout)
                self.assertIn("doctor: FAIL", rt.stdout)
                self.assertEqual(probe_entries(), [])
                self.assertFalse(st.exists())

        # existing state must not be created/chmod/touched when roots invalid
        self.cfg_path.write_text('allowed_roots = ["/no/such/cw126/existing"]\n',
                                 encoding="utf-8")
        ex = self.home / "state_roots_existing"
        (ex / "events").mkdir(parents=True)
        os.chmod(ex, 0o755)
        os.chmod(ex / "events", 0o755)
        (ex / "calls.jsonl").write_text('{"keep": 1}\n', encoding="utf-8")
        os.chmod(ex / "calls.jsonl", 0o644)
        (ex / "events" / "old.jsonl").write_text('{"x": 1}\n', encoding="utf-8")
        os.chmod(ex / "events" / "old.jsonl", 0o644)

        def snap(root):
            out = {}

            def rec(p):
                s = os.lstat(p)
                if stat.S_ISDIR(s.st_mode):
                    out[str(p)] = ("dir", stat.S_IMODE(s.st_mode),
                                   s.st_mtime_ns, s.st_ctime_ns)
                    for n in sorted(os.listdir(p)):
                        rec(os.path.join(p, n))
                else:
                    out[str(p)] = ("file", stat.S_IMODE(s.st_mode),
                                   s.st_mtime_ns, s.st_ctime_ns,
                                   Path(p).read_bytes())

            rec(str(root))
            return out

        before = snap(ex)
        if self.fake_log.exists():
            self.fake_log.unlink()
        env_ex = {"PATH": str(bindir), "CLAUDE_WORKER_STATE_DIR": str(ex)}
        r_ex = self.run_cw(["doctor", "--json"], env_extra=env_ex)
        self.assertEqual(r_ex.returncode, 1)
        self.assertEqual(snap(ex), before)
        self.assertEqual(probe_entries(), [])
        r_ex2 = self.run_cw(["doctor", "--no-probe", "--json"], env_extra=env_ex)
        self.assertEqual(r_ex2.returncode, 1)
        self.assertEqual(snap(ex), before)
        self.assertEqual(probe_entries(), [])

        # missing config file still uses defaults and keeps normal behavior
        self.cfg_path.unlink()
        if self.fake_log.exists():
            self.fake_log.unlink()
        stm = self.home / "state_missing_cfg_normal"
        env_m = {"PATH": str(bindir), "CLAUDE_WORKER_STATE_DIR": str(stm)}
        rm = self.run_cw(["doctor", "--no-probe", "--json"], env_extra=env_m)
        self.assertEqual(rm.returncode, 0, rm.stdout + rm.stderr)
        dm = self._strict_json(rm.stdout)
        self.assertEqual(dm["overall"], "PASS")
        cm = {c["name"]: c for c in dm["checks"]}
        self.assertEqual(cm["config"]["status"], "PASS")
        self.assertIn("not found; using defaults", cm["config"]["message"])
        self.assertIn("skipped (--no-probe)", cm["probe"]["message"])
        self.assertEqual(probe_entries(), [])
        if self.fake_log.exists():
            self.fake_log.unlink()
        rn = self.run_cw(["doctor", "--json"], env_extra=env_m)
        self.assertEqual(rn.returncode, 0, rn.stdout + rn.stderr)
        dn = self._strict_json(rn.stdout)
        self.assertEqual(dn["overall"], "PASS")
        self.assertEqual(dn["probe"]["status"], "PASS")
        self.assertEqual(dn["probe"]["model"], "fake-model")
        self.assertEqual(len(probe_entries()), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
