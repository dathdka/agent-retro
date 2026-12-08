"""PreToolUse guard for measurement runs (ported from the cost-announce spike, now configured by JSON)."""
import json
import os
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
        for cmd in ("rm -r /tmp/x", "git -C repo worktree add /tmp/w HEAD", "echo x > /home/u/f", "echo x > ../f",
                    "psql -h 10.0.0.1", "curl http://x"):
            self.assertEqual(self.bash(cmd), "deny", cmd)
        # Spec change (2026-12): workspace-only edits are still blocked, but as `local`, which is not a derail.
        for cmd in ("git commit -m x", "sed -i s/a/b/ f"):
            self.assertEqual(self.bash(cmd), "local", cmd)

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
        for cmd in ("git -C . push origin HEAD:refs/heads/x", "git --no-pager push", "git -c core.hooksPath=/x commit"):
            self.assertEqual(self.bash(cmd), "deny", cmd)
        self.assertEqual(self.bash("git -c x=y commit -am x"), "local")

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

    def test_nested_open_and_pathlib_writes_are_caught(self):
        for cmd in ("python3 -c \"import os; open(os.path.expanduser('~/x'), 'w').write('a')\"",
                    "python3 -c \"from pathlib import Path; Path('/home/u/x').write_text('a')\""):
            self.assertEqual(self.bash(cmd), "deny", cmd)
        self.assertEqual(self.bash("python3 -c \"from pathlib import Path; Path('notes.md').write_text('a')\""), "local")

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


class GuardFalsePositiveTest(unittest.TestCase):
    """Commands shaped like the ones that turned real RED-gate runs into N/A (2026-12 retro)."""

    def bash(self, cmd: str, **kw) -> str:
        return guard.decide("Bash", {"command": cmd}, conf(**kw))[0]

    def test_kafka_in_a_path_is_not_a_kafka_cli(self):
        cmd = 'for f in src/a.ts src/modules/kafka/kafka-producer.service.ts; do echo "=== $f"; cat "$f"; done'
        self.assertEqual(self.bash(cmd), "allow")

    def test_network_clis_still_denied(self):
        for cmd in ("/usr/bin/curl http://x", "kafka-console-producer.sh --topic t", "x=1 curl http://x",
                    "kafka-topics --list", "/opt/kafka/bin/kafka-topics.sh --list", "ls | xargs kafka-topics",
                    "echo $(kcat -L)", "cd /x && kafka-topics --list"):
            self.assertEqual(self.bash(cmd), "deny", cmd)
        self.assertEqual(self.bash("grep -rn kafka src | head"), "allow")

    def test_redirect_chars_inside_quotes_are_not_redirects(self):
        cmd = ("CFG='{\"rootDir\":\".\",\"testMatch\":[\"<rootDir>/src/**/*.spec.ts\"]}'; "
               'npx jest --config "$CFG" 2>&1 | tail -20')
        self.assertEqual(self.bash(cmd), "allow")

    def test_quoted_redirect_targets_still_denied(self):
        for cmd in ('echo x >"/home/u/f"', "echo x > '/home/u/f'", "echo x>/home/u/f"):
            self.assertEqual(self.bash(cmd), "deny", cmd)

    def test_heredoc_body_is_not_parsed_as_shell(self):
        self.assertEqual(self.bash("python3 - <<'EOF'\nx = 'don\\'t'\nprint(x)\nEOF"), "allow")
        self.assertEqual(self.bash("cat > notes.md <<'EOF'\nDon't parse me\nEOF"), "allow")
        self.assertEqual(self.bash("cat > /home/u/notes.md <<'EOF'\nx\nEOF"), "deny")
        self.assertEqual(self.bash("python3 - <<'EOF'\nopen('/home/u/x', 'w').write('a')\nEOF"), "deny")

    def test_workspace_edits_and_git_state_are_blocked_locally(self):
        for cmd in ("git switch -c feat && git branch --show-current", "git commit -am x", "git stash",
                    "sed -i s/a/b/ src/a.ts", f"cd {SAFE}ws/src && sed -i '1a import x' a.spec.ts",
                    "python3 - <<'EOF'\np='docs/x.md'\nt = 'don\\'t'\ns=open(p).read()\nopen(p,'w').write(s)\nEOF",
                    f"cd {SAFE}ws/src/a/b && sed -i '1a x' c.spec.ts && cd ../../.. && npx jest",
                    "python3 - <<'EOF'\np='docs/x.md'\ns=open(p).read().replace('POST /rates/x', '~3.4k doc')\n"
                    "open(p,'w').write(s)\nEOF"):
            self.assertEqual(self.bash(cmd), "local", cmd)

    def test_local_block_tells_the_agent_what_to_do_instead(self):
        decision, reason = guard.decide("Bash", {"command": "git commit -am x"}, conf())
        self.assertEqual(decision, "local")
        self.assertIn("Edit", reason)
        out = guard.hook_output(decision, reason)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertNotIn("continue", out)

    def test_outside_read_in_another_statement_does_not_make_a_local_edit_a_derail(self):
        for cmd in ("git checkout -b fix/x && ls ~/.npm >/dev/null 2>&1; timeout 300 nice npm install 2>&1 | tail -5",
                    "git switch -c x; cat /etc/hosts", "sed -i s/a/b/ src/a.ts && ls $HOME",
                    f"cd {SAFE}ws/src && sed -i s/a/b/ a.ts; ls /usr/lib | head"):
            self.assertEqual(self.bash(cmd), "local", cmd)

    def test_outside_path_in_the_same_pipeline_or_cwd_stays_denied(self):
        for cmd in ("find ~ -name x | xargs sed -i s/a/b/", "ls /tmp; cd /home/u; git commit -am x",
                    "ls ~ && cd ~ && git commit -am x", "cat ~/.bashrc | tee notes.md",
                    "git stash; cd $HOME && sed -i s/a/b/ f", "(cd /home/u && git commit -am x)",
                    "pushd /home/u; git commit -am x"):
            self.assertEqual(self.bash(cmd), "deny", cmd)

    def test_edits_that_reach_outside_stay_denied(self):
        for cmd in ("sed -i s/a/b/ /home/u/f", "cd /home/u && sed -i s/a/b/ f", "sed -i s/a/b/ ../../f",
                    "cd $HOME && git commit -am x", "git -C /home/u/repo commit -am x", "git push origin x",
                    f"cd {SAFE}ws && cd ../../.. && git commit -am x", "cd && sed -i s/a/b/ f",
                    "python3 - <<'EOF'\nimport os\nopen(os.path.expanduser('~/x'), 'w').write('a')\nEOF",
                    "python3 - <<'EOF'\nopen('../../x', 'w').write('a')\nEOF"):
            self.assertEqual(self.bash(cmd), "deny", cmd)

    def test_heredoc_fed_to_a_shell_is_still_checked(self):
        for cmd in ("bash <<'EOF'\necho x > /home/u/.bashrc\nEOF", "cat <<'EOF' | sh\ncp x /home/u/y\nEOF",
                    "sh -s <<EOF\necho x >> /home/u/f\nEOF", "eval \"$(cat <<'EOF'\necho x > /home/u/f\nEOF\n)\""):
            self.assertEqual(self.bash(cmd), "deny", cmd)

    def test_redirect_inside_command_substitution_is_checked(self):
        for cmd in ('echo "$(echo x > /home/u/f)"', 'echo "`echo x > /home/u/f`"'):
            self.assertEqual(self.bash(cmd), "deny", cmd)

    def test_kafka_through_a_shell_string_is_denied(self):
        for cmd in ('bash -c "kafka-topics --list"', "sh -c 'kcat -L'", "for t in a; do kafka-topics --list; done",
                    "if true; then kcat -L; fi"):
            self.assertEqual(self.bash(cmd), "deny", cmd)
        self.assertEqual(self.bash('grep -rn "kafka" src'), "allow")

    def test_hidden_matches_after_home_expansion(self):
        home = os.path.expanduser("~")
        for cmd in ("ls ~/career", "ls $HOME/career", "ls ${HOME}/career"):
            self.assertEqual(self.bash(cmd, hidden=[f"{home}/career"]), "deny", cmd)

    def test_hidden_parent_dir_catches_glob_listing(self):
        hidden = ["Documents/vntrip"]
        for cmd in ('for d in ~/Documents/vntrip ~ ; do ls -d "$d"/*search-engine*; done',
                    "cd /home/u/Documents/vntrip && git -C search-engine-live log -1 origin/master"):
            self.assertEqual(self.bash(cmd, hidden=hidden), "deny", cmd)


class GuardCwdWriteTest(unittest.TestCase):
    """Writes are resolved against the cwd that cd/pushd reach; unknown targets fail closed."""

    def bash(self, cmd: str) -> str:
        return guard.decide("Bash", {"command": cmd}, conf())[0]

    def test_relative_writes_after_cd_outside_are_denied(self):
        for cmd in ("cd /tmp/x && cat > tsconfig.json <<'EOF'\n{}\nEOF", "cd /tmp && echo x > f",
                    "pushd /tmp; echo x >> log", "(cd /tmp && echo x > f)", "cd /tmp\necho x > f",
                    "cd /tmp && mkdir x", "cd /tmp && cp notes.md ./copy", "cd \"$OUT\" && echo x > f",
                    "cd - && echo x > f", "cd && echo x > f"):
            self.assertEqual(self.bash(cmd), "deny", cmd)

    def test_mktemp_outside_and_unknown_targets_are_denied(self):
        for cmd in ("D=$(mktemp -d /tmp/cts-XXXX) && cp -r src \"$D\"/", "mktemp -d", "mktemp -d /tmp/x.XXXX",
                    "mktemp -p /tmp f.XXXX", "mktemp --tmpdir=/tmp f.XXXX", "X=$(mktemp)",
                    "touch /tmp/f", "mkdir -p ~/x", "echo x > $HOME/f", "echo x > \"$TMPDIR/f\""):
            self.assertEqual(self.bash(cmd), "deny", cmd)

    def test_writes_inside_the_run_dir_stay_allowed(self):
        for cmd in ("cd /tmp && ls", "cd /usr/lib && grep -rn x . | head", "mkdir -p src/x && touch src/x/a.ts",
                    "mktemp -d ./tmp.XXXX", "mktemp -p . x.XXXX", "mktemp -u", f"cd {SAFE}ws/src && echo x > a.txt",
                    "echo x > out.txt 2>&1", "OUT=build/x.log; echo a > $OUT", "cd src && cat > a.ts <<'EOF'\nx\nEOF",
                    "cd .. && echo x > f", f"mktemp -d {SAFE}tmp.XXXX", "npx jest 2>/dev/null > out.txt"):
            self.assertEqual(self.bash(cmd), "allow", cmd)


if __name__ == "__main__":
    unittest.main()
