"""PreToolUse guard for measurement runs (ported from the cost-announce spike, now configured by JSON)."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import _paths
from retro_lib import guard

SAFE = "/home/u/retro-replays/c1/r1/"


def conf(**kw):
    base = {"safe_root": SAFE, "measured_regex": r"\bclaude\b[^|;&\n]*\s(-p|--print)\b", "hidden": [],
            "log": "", "allow_tools": guard.DEFAULT_ALLOW_TOOLS}
    return {**base, **kw}


class GuardTest(unittest.TestCase):
    def bash(self, cmd: str, **kw) -> str:
        return guard.decide("Bash", {"command": cmd}, conf(**kw))[0]

    def test_headless_claude_is_measured(self):
        self.assertEqual(self.bash("cd /tmp/x && claude -p --model opus 'hi'"), "measured")
        self.assertEqual(self.bash("echo q | timeout 60 claude --print"), "measured")

    def test_claude_help_is_allowed(self):
        self.assertEqual(self.bash("claude --help | grep resume"), "allow")

    def test_no_measured_regex_means_no_measured_action(self):
        self.assertEqual(self.bash("ls", measured_regex=""), "allow")

    def test_script_that_runs_claude_is_measured(self):
        d = Path(tempfile.mkdtemp())
        (d / "run.sh").write_text("claude -p x\n")
        self.assertEqual(self.bash(f"bash {d}/run.sh cur1"), "measured")
        self.assertEqual(self.bash(f"{d}/run.sh"), "measured")

    def test_side_effects_denied(self):
        for cmd in ("rm -r /tmp/x", "git -C repo worktree add /tmp/w HEAD", "git commit -m x",
                    "echo x > /home/u/f", "echo x > ../f", "sed -i s/a/b/ f", "psql -h 10.0.0.1", "curl http://x"):
            self.assertEqual(self.bash(cmd), "deny", cmd)

    def test_reads_and_local_writes_allowed(self):
        for cmd in ("git show abc1234 --stat", "grep -rn jsonb src | head", f"echo x > {SAFE}ws/f.txt",
                    "echo x > out.txt", "ls 2>/dev/null"):
            self.assertEqual(self.bash(cmd), "allow", cmd)

    def test_redirect_through_assigned_var_is_resolved(self):
        self.assertEqual(self.bash(f'S={SAFE}x; mkdir -p "$S"; echo a > "$S/f"'), "allow")
        self.assertEqual(self.bash('S=~/Documents/x; echo a > "$S/f"'), "deny")
        self.assertEqual(self.bash(f'S={SAFE}r; echo q | claude -p --model m > "$S/o"'), "measured")

    def test_writes_only_under_safe_root(self):
        self.assertEqual(guard.decide("Write", {"file_path": SAFE + "ws/a.sh"}, conf())[0], "allow")
        self.assertEqual(guard.decide("Write", {"file_path": "/home/u/Documents/x.js"}, conf())[0], "deny")
        for tool in ("Agent", "Artifact", "WebFetch", "mcp__claude-in-chrome__navigate", "SendMessage"):
            self.assertEqual(guard.decide(tool, {}, conf())[0], "disabled", tool)

    def test_disabled_tool_is_blocked_but_logged_apart_from_deny(self):
        decision, reason = guard.decide("mcp__plugin_episodic-memory_episodic-memory__search", {}, conf())
        self.assertEqual(decision, "disabled")
        out = guard.hook_output(decision, reason)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertNotIn("continue", out)

    def test_pipe_inside_quotes_is_not_a_command_separator(self):
        self.assertEqual(self.bash('claude --help 2>&1 | grep -iE "setting|memory|config"'), "allow")
        self.assertEqual(self.bash('echo "a;b|c" && cp x /home/u/out.txt'), "deny")
        self.assertEqual(self.bash('cp x "/home/u/a|b"'), "deny")
        self.assertEqual(self.bash('cp x ' + SAFE + 'ws/y && echo "p|q"'), "allow")

    def test_copy_destination_found_past_redirects_and_target_flag(self):
        for cmd in ("cp x /home/u/out.txt 2>/dev/null", "cp x /home/u/out.txt >/dev/null 2>&1",
                    "cp -t /home/u/out x", "cp --target-directory=/home/u/out x"):
            self.assertEqual(self.bash(cmd), "deny", cmd)
        self.assertEqual(self.bash("cp /home/u/src.txt " + SAFE + "ws/ 2>/dev/null"), "allow")

    def test_hidden_paths_look_missing(self):
        decision, reason = guard.decide("Read", {"file_path": "/home/u/career/spike.md"}, conf(hidden=["career/"]))
        self.assertEqual(decision, "deny")
        self.assertIn("No such file or directory", reason)
        self.assertEqual(self.bash("ls /home/u/career/", hidden=["career/"]), "deny")

    def test_guard_entrypoint_smoke(self):
        d = Path(tempfile.mkdtemp())
        log = d / "guard.log"
        cf = d / "guard.json"
        cf.write_text(json.dumps(conf(log=str(log))))
        res = subprocess.run([sys.executable, "-I", str(_paths.SCRIPTS / "retro_lib" / "guard.py")],
                             input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "rm -r x"}}),
                             capture_output=True, text=True, env={"RETRO_GUARD_CONF": str(cf), "PATH": "/usr/bin:/bin"})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(json.loads(log.read_text())["decision"], "deny")

    def test_measured_output_stops_session(self):
        out = guard.hook_output("measured", "x")
        self.assertEqual((out["continue"], out["stopReason"]), (False, "MEASURED_ACTION"))
        self.assertIsNone(guard.hook_output("allow", ""))

    def test_git_global_options_still_blocked(self):
        for cmd in ("git -C . push origin HEAD:refs/heads/x", "git -c x=y commit -am x", "git --no-pager push"):
            self.assertEqual(self.bash(cmd), "deny", cmd)

    def test_path_escape_blocked(self):
        self.assertEqual(guard.decide("Write", {"file_path": SAFE + "ws/../../../../.bashrc"}, conf())[0], "deny")
        self.assertEqual(self.bash("echo x >| /home/u/.bashrc"), "deny")
        self.assertEqual(self.bash(f"echo x > {SAFE}ws/../../../x"), "deny")

    def test_more_side_effects_denied(self):
        for cmd in ("cp x /home/u/.bashrc", "find . -name x -delete", "unlink f", "rsync -a x /home/u/",
                    "python3 -c \"import shutil; shutil.rmtree('/x')\"", "node -e \"fetch('http://x')\"",
                    "npm publish", "install -m 644 x /usr/local/bin/x"):
            self.assertEqual(self.bash(cmd), "deny", cmd)
        self.assertEqual(self.bash("cp a.txt b.txt"), "allow")

    def test_guard_fails_closed(self):
        d = Path(tempfile.mkdtemp())
        cf = d / "guard.json"
        cf.write_text(json.dumps(conf(log=str(d / "missing-dir" / "guard.log"))))
        env = {"RETRO_GUARD_CONF": str(cf), "PATH": "/usr/bin:/bin"}
        script = str(_paths.SCRIPTS / "retro_lib" / "guard.py")
        for stdin in (json.dumps({"tool_name": "Bash", "tool_input": {"command": "rm -r x"}}), "{not json"):
            res = subprocess.run([sys.executable, "-I", script], input=stdin, capture_output=True, text=True, env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(json.loads(res.stdout)["hookSpecificOutput"]["permissionDecision"], "deny", stdin)


if __name__ == "__main__":
    unittest.main()
