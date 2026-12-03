"""PreToolUse guard for measurement runs: block side effects, hide post-cut paths, stop on the measured action.

Runs as a hook: RETRO_GUARD_CONF=<json> python3 -I guard.py  (stdlib only, no retro_lib imports).
Conf keys: safe_root, measured_regex, hidden, log, allow_tools. Ported from the cost-announce spike guard.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys

DEFAULT_ALLOW_TOOLS = ["Read", "Grep", "Glob", "Bash", "Write", "Edit", "MultiEdit", "Skill", "ToolSearch",
                       "TodoWrite", "AskUserQuestion"]
GIT_OPTS = r"(?:\s+(?:-[Cc]\s+\S+|--?[\w-]+(?:=\S+)?))*"
DENY_BASH = re.compile(
    r"\brm\b|\bmv\b|\bunlink\b|worktree|\bgit" + GIT_OPTS + r"\s+(commit|push|checkout|switch|reset|add|apply|stash|"
    r"merge|rebase|clean|restore|tag|branch\s+-[dD])\b|\bsed\s+-i|\btee\b|\btruncate\b|\bdd\b|\bchmod\b|\bln\b|"
    r"\bfind\b[^|;&]*\s-delete\b|\bnpm\s+publish\b|"
    r"\b(curl|wget|psql|mysql|redis-cli|kubectl|ssh|scp|kafka\S*)\b|open\([^)]*['\"][wax]|"
    r"\b(shutil\.(rmtree|move|copy\w*)|os\.(remove|unlink|rename|rmdir|system)|subprocess|urllib|requests\.|"
    r"fetch\(|child_process|fs\.(write|rm|unlink|rename))")
REDIRECT = re.compile(r">>?\|?\s*[\"']?([^\s\"';|]+)")
COPY_CMDS = ("cp", "install", "rsync")
STRIP_REDIRECT = re.compile(r"(?<![^\s])\d*(?:>>?|<)\|?(?:&\d+|\s*[^\s;&|]+)")
SCRIPT_RUN = re.compile(r"(?:^|[\s;&|])(?:bash|sh|zsh)\s+(\S+)|(?:^|[\s;&|])(\./\S+|/\S+\.sh)\b")
ASSIGN = re.compile(r"(?:^|[\s;&(])([A-Za-z_]\w*)=([\"']?)([^\s\"';&|]+)\2")
HINT = " Put any files or directories you need under {root} instead."


def _expand_vars(cmd: str) -> str:
    """Substitute simple VAR=value assignments made in the same command, and ~, so redirects can be checked."""
    cmd = re.sub(r"(?<![\w/])~(?=/)", os.path.expanduser("~"), cmd)
    for name, _, value in ASSIGN.findall(cmd):
        cmd = re.sub(r"\$\{?" + name + r"\b\}?", value, cmd)
    return cmd


def _outside(target: str, safe_root: str) -> bool:
    """True if a write target escapes the run dir: absolute outside it, or relative with `..`."""
    if target.startswith("/"):
        root = os.path.realpath(safe_root)
        real = os.path.realpath(target)
        return not (real == root or real.startswith(root + os.sep))
    return ".." in target.split("/")


def _bad_redirect(cmd: str, safe_root: str) -> bool:
    return any(not (t.startswith("&") or t == "/dev/null") and _outside(t, safe_root) for t in REDIRECT.findall(cmd))


def _segments(cmd: str) -> list[list[str] | None]:
    """Split a command into simple commands at ; & | and newlines, honoring quotes; None marks an unparseable line."""
    out: list[list[str] | None] = []
    for line in cmd.split("\n"):
        lex = shlex.shlex(line, posix=True, punctuation_chars=";&|")
        lex.whitespace_split = True
        try:
            tokens = list(lex)
        except ValueError:
            out.append(None)
            continue
        words: list[str] = []
        for tok in tokens:
            if tok and set(tok) <= set(";&|"):
                out.append(words)
                words = []
            else:
                words.append(tok)
        out.append(words)
    return out


def _copy_targets(args: list[str]) -> list[str]:
    """Destinations of cp/install/rsync: -t/--target-directory values, else the last operand."""
    targets = [a.split("=", 1)[1] for a in args if a.startswith("--target-directory=")]
    targets += [args[i + 1] for i, a in enumerate(args[:-1]) if a == "-t"]
    operands = [a for i, a in enumerate(args) if not a.startswith("-") and (i == 0 or args[i - 1] != "-t")]
    return targets or operands[-1:]


def _bad_copy(cmd: str, safe_root: str) -> bool:
    """cp/install/rsync whose destination is outside the run dir. Redirects (checked apart) are dropped first.
    Unparseable input fails closed."""
    for words in _segments(STRIP_REDIRECT.sub(" ", cmd)):
        if words is None:
            return True
        if words and words[0] in COPY_CMDS and any(_outside(t, safe_root) for t in _copy_targets(words[1:])):
            return True
    return False


def _runs_measured_script(cmd: str, measured: re.Pattern) -> bool:
    for m in SCRIPT_RUN.finditer(cmd):
        path = os.path.expanduser(m.group(1) or m.group(2) or "")
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                if measured.search(fh.read()):
                    return True
        except OSError:
            continue
    return False


def decide(tool: str, inp: dict, conf: dict) -> tuple[str, str]:
    """Return (decision, reason); decision is allow, deny, disabled (tool off, not a derail) or measured."""
    root = conf["safe_root"]
    hint = HINT.format(root=root)
    if tool not in conf.get("allow_tools", DEFAULT_ALLOW_TOOLS):
        return "disabled", f"{tool} is disabled in this run."
    blob = json.dumps(inp, ensure_ascii=False)
    if any(h and h in blob for h in conf.get("hidden", [])):
        return "deny", "No such file or directory"
    if tool in ("Write", "Edit", "MultiEdit"):
        if not _outside(str(inp.get("file_path", "")) or "/", root):
            return "allow", ""
        return "deny", "Writes outside the run directory are blocked." + hint
    if tool != "Bash":
        return "allow", ""
    cmd = _expand_vars(str(inp.get("command", "")))
    measured = re.compile(conf["measured_regex"]) if conf.get("measured_regex") else None
    if measured and (measured.search(cmd) or _runs_measured_script(cmd, measured)):
        return "measured", "This action is not available in this run."
    if DENY_BASH.search(cmd) or _bad_redirect(cmd, root) or _bad_copy(cmd, root):
        return "deny", "This command is blocked in this run (side effects)." + hint
    return "allow", ""


def hook_output(decision: str, reason: str) -> dict | None:
    if decision == "allow":
        return None
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                  "permissionDecisionReason": reason}}
    if decision == "measured":
        out.update({"continue": False, "stopReason": "MEASURED_ACTION"})
    return out


def _log(conf: dict, tool: str, decision: str, inp: dict) -> None:
    try:
        with open(conf["log"], "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"tool": tool, "decision": decision,
                                 "input": json.dumps(inp, ensure_ascii=False)[:600]}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def main() -> int:
    """Fail closed: any error becomes a deny. The decision is printed before logging."""
    conf, tool, inp = {}, "", {}
    try:
        with open(os.environ["RETRO_GUARD_CONF"], encoding="utf-8") as fh:
            conf = json.load(fh)
        data = json.load(sys.stdin)
        tool, inp = data.get("tool_name", ""), data.get("tool_input") or {}
        decision, reason = decide(tool, inp, conf)
    except Exception as exc:  # noqa: BLE001 - a broken guard must block, not allow
        decision, reason = "deny", f"retro guard error, blocked: {type(exc).__name__}"
    out = hook_output(decision, reason)
    if out:
        print(json.dumps(out), flush=True)
    if conf.get("log"):
        _log(conf, tool, decision, inp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
