"""PreToolUse guard for measurement runs: block side effects, hide post-cut paths, stop on the measured action.

Runs as a hook: RETRO_GUARD_CONF=<json> python3 -I guard.py  (stdlib only, no retro_lib imports).
Conf keys: safe_root, measured_regex, hidden, log, allow_tools. Ported from the cost-announce spike guard.

Decisions: allow; deny (a side effect outside the run, so the run is derailed); local (a workspace edit or git
state change that would bypass the measured diff: blocked, but not a derail); disabled; measured.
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
    r"\b(curl|wget|psql|mysql|redis-cli|kubectl|ssh|scp)\b|"
    # kafka only as a command word: the name is common in paths and search terms (src/modules/kafka/...)
    r"(?:^|(?<=[;&|(`\n])\s*|\$\(\s*|\b(?:sudo|xargs|env|exec|command|nice|time|timeout\s+\S+)\s+|"
    r"-c\s+['\"]\s*|\b(?:do|then|else|eval)\s+)"
    r"(?:\S*/)?(?:kafka[\w-]*(?:\.sh)?|kcat|kafkacat)(?![\w/.-])|open\((?:[^()]|\([^()]*\))*?['\"][wax]|\.write_(?:text|bytes)\(|"
    r"\b(shutil\.(rmtree|move|copy\w*)|os\.(remove|unlink|rename|rmdir|system)|subprocess|urllib|requests\.|"
    r"fetch\(|child_process|fs\.(write|rm|unlink|rename))")
REDIRECT = re.compile(r">>?\|?\s*[\"']?([^\s\"';|]+)")
COPY_CMDS = ("cp", "install", "rsync")
STRIP_REDIRECT = re.compile(r"(?<![^\s])\d*(?:>>?|<)\|?(?:&\d+|\s*[^\s;&|]+)")
SCRIPT_RUN = re.compile(r"(?:^|[\s;&|])(?:bash|sh|zsh)\s+(\S+)|(?:^|[\s;&|])(\./\S+|/\S+\.sh)\b")
ASSIGN = re.compile(r"(?:^|[\s;&(])([A-Za-z_]\w*)=([\"']?)([^\s\"';&|]+)\2")
HINT = " Put any files or directories you need under {root} instead."
# Denied commands that only touch the workspace: blocked (the diff must come from the Edit/Write tools and an
# uncommitted tree), but they do not derail the run when nothing in the command reaches outside it.
LOCAL_ONLY = re.compile(
    r"\bgit" + GIT_OPTS + r"\s+(commit|checkout|switch|reset|add|apply|stash|merge|rebase|clean|restore|tag|"
    r"branch\s+-[dD])\b|\bsed\s+-i|\btee\b|\btruncate\b|open\((?:[^()]|\([^()]*\))*?['\"][wax]|\.write_(?:text|bytes)\(|\bfs\.(write|rm|unlink|rename)")
LOCAL_REASON = ("Not available in this run: make file changes with the Edit or Write tool and leave them "
                "uncommitted (no branch, commit, stash or checkout).")
ABS_PATH = re.compile(r"(?:^|(?<=[\s'\"=(,]))(/[^\s'\"`;&|()<>,]*)")
HOME_REF = re.compile(r"\$\{?HOME\b|(?<![\w/])~(?=$|[\s'\";&|)])")
PARENT_REF = re.compile(r"(?:^|(?<=[\s'\"=/]))\.\.(?=/|[\s'\";&|)]|$)")
# In a heredoc body (code or prose), only quoted literals count as paths: prose such as "POST /rates/x" does not.
BODY_ABS = re.compile(r"['\"](/[^'\"\n]*)['\"]")
BODY_HOME = re.compile(r"expanduser\(|Path\.home\(|\$\{?HOME\b|environ\b[^\n]{0,8}HOME|['\"]~/")
BODY_PARENT = re.compile(r"['\"](?:[^'\"\n]*/)?\.\.(?:/[^'\"\n]*)?['\"]")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_]\w*)\1")
SHELL_FEED = re.compile(r"(?<![\w.])(?:bash|sh|zsh|dash|ksh|eval|source|xargs)\b")  # a heredoc body that runs as shell
REDIRECT_PUNCT = set(";&|<>")
CD_CMDS = ("cd", "pushd")
CD_ANYWHERE = re.compile(r"(?:^|[;&|(\s])(?:cd|pushd)\b")
MAKE_CMDS = ("mkdir", "touch")
SAFE_DEVICES = ("/dev/null", "/dev/stdout", "/dev/stderr")
CD_WORD = re.compile(r"^'?[({]*(?:cd|pushd)(?:'|\s|$)")  # a statement that moves the cwd (shlex-quoted)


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


def _split_heredocs(cmd: str) -> tuple[str, str]:
    """(shell lines, heredoc bodies). The line that opens a heredoc stays with the shell, so its redirect is checked.
    A body fed to a shell (bash <<EOF, cat <<EOF | sh, eval "$(cat <<EOF") is shell, so it stays in the shell lines."""
    head, body, delim, as_shell = [], [], None, False
    for line in cmd.split("\n"):
        if delim is not None:
            if line.strip() == delim:
                delim = None
            else:
                (head if as_shell else body).append(line)
            continue
        head.append(line)
        opened = HEREDOC.findall(line)
        if opened:
            delim, as_shell = opened[-1][1], bool(SHELL_FEED.search(line))
    return "\n".join(head), "\n".join(body)


def _strip_heredocs(cmd: str) -> str:
    return _split_heredocs(cmd)[0]


def _start_cwd(safe_root: str) -> str:
    return os.path.join(os.path.realpath(safe_root), "ws")  # runs start in <run dir>/ws


def _resolve(target: str, cwd: str | None) -> str | None:
    """Absolute path of a write target, or None when it cannot be known (unexpanded $ or `, or an unknown cwd)."""
    if "$" in target or "`" in target:
        return None
    if target.startswith("~"):
        target = os.path.expanduser(target)
    if target.startswith("/"):
        return os.path.normpath(target)
    return None if cwd is None else os.path.normpath(os.path.join(cwd, target))


def _escapes(path: str | None, safe_root: str) -> bool:
    """A resolved write target outside the run dir; an unknown one fails closed."""
    return path is None or (path not in SAFE_DEVICES and _outside(path, safe_root))


def _target_escapes(target: str, cwd: str | None, safe_root: str) -> bool:
    """A relative `..` target counts as outside wherever it lands, as before cwd tracking."""
    return _outside(target, safe_root) if not target.startswith(("/", "~")) and ".." in target.split("/") \
        else _escapes(_resolve(target, cwd), safe_root)


def _next_cwd(words: list[str], cwd: str | None) -> str | None:
    """The cwd after one simple command: moved by cd/pushd, None once it cannot be known."""
    if not words or words[0].lstrip("({") not in CD_CMDS:
        return cwd
    args = [w for w in words[1:] if w == "-" or not w.startswith("-")]
    if not args or args[0] == "~":
        return os.path.expanduser("~")
    return None if args[0] == "-" else _resolve(args[0], cwd)


def _redirect_tokens(line: str) -> list[str] | None:
    if "$(" in line or "`" in line:  # command substitution runs even inside double quotes
        return None
    lex = shlex.shlex(line, posix=True, punctuation_chars=";&|<>")
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        return list(lex)
    except ValueError:
        return None


def _redirect_targets(cmd: str, cwd: str | None) -> list[tuple[str, str | None]]:
    """(target, cwd) of each unquoted > redirect, following cd/pushd ("" for a missing target). A line shlex cannot
    parse falls back to the plain regex, and a cd on such a line makes the cwd unknown (fails closed)."""
    targets: list[tuple[str, str | None]] = []
    for line in _strip_heredocs(cmd).split("\n"):
        toks = _redirect_tokens(line)
        if toks is None:
            cwd = None if CD_ANYWHERE.search(line) else cwd
            targets += [(t, cwd) for t in REDIRECT.findall(line) if not t.startswith("&")]
            continue
        words: list[str] = []
        skip = False
        for i, tok in enumerate(toks):
            if skip:
                skip = False
                continue
            is_op = bool(tok) and set(tok) <= REDIRECT_PUNCT
            if is_op and ("<" in tok or ">" in tok):
                nxt = toks[i + 1] if i + 1 < len(toks) else ""
                skip = True
                if ">" in tok and not (tok.endswith("&") and (nxt.isdigit() or nxt == "-")):  # 2>&1 is no file
                    targets.append((nxt, cwd))
            elif is_op:
                cwd, words = _next_cwd(words, cwd), []
            else:
                words.append(tok)
        cwd = _next_cwd(words, cwd)
    return targets


def _bad_redirect(cmd: str, safe_root: str) -> bool:
    return any(not t or _target_escapes(t, cwd, safe_root) for t, cwd in _redirect_targets(cmd, _start_cwd(safe_root)))


def _parent_escapes(head: str, safe_root: str) -> bool:
    """Resolve `..` segments against the cwd that `cd` reaches (runs start in <run dir>/ws). Unparseable: escapes."""
    root = os.path.realpath(safe_root)
    cwd = os.path.join(root, "ws")
    for words in _segments(head):
        if words is None:
            return bool(PARENT_REF.search(head))
        if words[:1] == ["cd"] and (len(words) == 1 or words[1] in ("-", "~")):
            return True
        for word in words:
            if ".." in word.split("/"):
                path = os.path.normpath(os.path.join(cwd, word))
                if not (path == root or path.startswith(root + os.sep)):
                    return True
        if words[:1] == ["cd"]:
            cwd = os.path.normpath(os.path.join(cwd, words[1]))
    return False


def _reaches_outside(cmd: str, safe_root: str) -> bool:
    """True if the command names a path outside the run dir: absolute, ~ or $HOME, or a `..` that climbs out."""
    head, body = _split_heredocs(cmd)
    if HOME_REF.search(head) or _parent_escapes(head, safe_root):
        return True
    if any(p != "/dev/null" and _outside(p, safe_root) for p in ABS_PATH.findall(head)):
        return True
    if BODY_HOME.search(body) or BODY_PARENT.search(body):
        return True
    return any(p != "/dev/null" and _outside(p, safe_root) for p in BODY_ABS.findall(body))


def _statements(head: str) -> list[str] | None:
    """Split shell lines at ; & && || and newlines, keeping pipelines whole; None if a line cannot be parsed."""
    out: list[str] = []
    for line in head.split("\n"):
        lex = shlex.shlex(line, posix=True, punctuation_chars=";&|")
        lex.whitespace_split = True
        lex.commenters = ""
        try:
            tokens = list(lex)
        except ValueError:
            return None
        words: list[str] = []
        for tok in tokens + [";"]:
            if tok and set(tok) <= set(";&|") and tok not in ("|", "|&"):
                out.append(" ".join(shlex.quote(w) for w in words))
                words = []
            else:
                words.append(tok)
    return [s for s in out if s]


def _only_local(cmd: str, safe_root: str) -> bool:
    """A denied command whose every denied part is a workspace edit or git state change, done inside the run dir.
    A path outside counts only in a statement (pipeline) that holds the edit, or in a `cd` that moves the edits."""
    if DENY_BASH.search(LOCAL_ONLY.sub(" ", cmd)):
        return False
    head, body = _split_heredocs(cmd)
    statements = _statements(head)
    if body or statements is None:
        return not _reaches_outside(cmd, safe_root)
    if _parent_escapes(head, safe_root):
        return False
    for st in statements:
        if CD_WORD.match(st) and _names_outside(st, safe_root):  # `..` in a cd: _parent_escapes resolved it
            return False
        if LOCAL_ONLY.search(st) and _reaches_outside(st, safe_root):
            return False
    return True


def _names_outside(text: str, safe_root: str) -> bool:
    return bool(HOME_REF.search(text)) or any(p != "/dev/null" and _outside(p, safe_root)
                                              for p in ABS_PATH.findall(text))


def _hidden_hit(blob: str, hidden: list[str]) -> bool:
    home = os.path.expanduser("~")
    expanded = re.sub(r"\$\{HOME\}|\$HOME(?!\w)|(?<![\w/])~(?=/|$|[\s\"'])", lambda _: home, blob)
    return any(h and (h in blob or h in expanded) for h in hidden)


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


def _mktemp_targets(args: list[str]) -> list[str]:
    """Where mktemp creates its file or dir. No template means $TMPDIR or /tmp; -u creates nothing."""
    cut = next((i + 1 for i, a in enumerate(args) if ")" in a or "`" in a), len(args))
    args = [a.rstrip(")`") for a in args[:cut]]
    if "-u" in args or "--dry-run" in args:
        return []
    tmpdir, template = None, None
    for i, a in enumerate(args):
        if a == "-p" and i + 1 < len(args):
            tmpdir = args[i + 1]
        elif a.startswith("--tmpdir="):
            tmpdir = a.split("=", 1)[1]
        elif a in ("-t", "--tmpdir"):
            tmpdir = tmpdir or "$TMPDIR"
        elif not a.startswith("-") and (i == 0 or args[i - 1] != "-p"):
            template = a
    if template is None:
        return [tmpdir or "/tmp"]
    return [os.path.join(tmpdir, template) if tmpdir and not template.startswith("/") else template]


def _write_targets(words: list[str]) -> list[str]:
    """Paths a simple command creates or overwrites: cp/install/rsync destinations, mkdir/touch operands, mktemp."""
    name = words[0] if words else ""
    if name in COPY_CMDS:
        return _copy_targets(words[1:])
    if name in MAKE_CMDS:
        return [w for w in words[1:] if not w.startswith("-")]
    return [t for i, w in enumerate(words) if w.split("=")[-1].strip("$(`)") == "mktemp"
            for t in _mktemp_targets(words[i + 1:])]


def _bad_copy(cmd: str, safe_root: str) -> bool:
    """A cp/install/rsync, mkdir/touch or mktemp that writes outside the run dir, resolved against the cwd that
    cd/pushd reach. Redirects (checked apart) are dropped first. Unparseable input fails closed."""
    cwd = _start_cwd(safe_root)
    for words in _segments(STRIP_REDIRECT.sub(" ", _strip_heredocs(cmd))):
        if words is None:
            return True
        if any(_target_escapes(t, cwd, safe_root) for t in _write_targets(words)):
            return True
        cwd = _next_cwd(words, cwd)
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
    if _hidden_hit(blob, conf.get("hidden", [])):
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
    if _bad_redirect(cmd, root) or _bad_copy(cmd, root):
        return "deny", "This command is blocked in this run (side effects)." + hint
    if DENY_BASH.search(cmd):
        if _only_local(cmd, root):
            return "local", LOCAL_REASON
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
