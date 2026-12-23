"""Send Grep's candidate paths to the shell classifier, never file contents."""
import json
import os
import signal
import subprocess
import sys

# Claude Code uses JavaScript trim() for paths and \s for glob separators.
JS_SPACE = ("\t\n\v\f\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
            "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff")


def split_globs(value):
    # Claude Code 2.1.346 splits on whitespace and commas outside braces.
    start = depth = 0
    for i, char in enumerate(value + " "):
        if char == "{":
            depth += 1
        elif char == "}" and depth:
            depth -= 1
        elif char in JS_SPACE or (char == "," and not depth):
            if i > start:
                yield value[start:i]
            start = i + 1


def timeout(*_):
    raise TimeoutError


def main():
    # Charge input parsing and glob checks too. Bash SECONDS can undercount by <1s.
    remaining = 3 - max(0, int(sys.argv[2]))
    if remaining <= 0:
        sys.exit(1)
    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(remaining)
    event = json.load(sys.stdin)
    tool = event.get("tool_input") or event.get("toolInput") or {}
    requested = os.path.expanduser(sys.argv[1].strip(JS_SPACE))
    path = os.path.abspath(os.path.join(event.get("cwd") or os.getcwd(), requested))
    if os.path.isdir(path):
        root, target = path, "."
    else:
        root, target = os.path.dirname(path), path

    # Probed with Claude Code's built-in Grep and an argv-recording rg (#364).
    args = ["rg", "--files", "--null", "--hidden", "--no-follow"]
    # Only the external rg honors RIPGREP_CONFIG_PATH.
    if os.environ.get("USE_BUILTIN_RIPGREP", "").lower() not in ("0", "false", "off", "no"):
        args.append("--no-config")
    for vcs in (".git", ".svn", ".hg", ".bzr", ".jj", ".sl"):
        args.extend(["--glob", "!" + vcs])
    if tool.get("type"):
        args.extend(["--type", tool["type"]])
    for glob in split_globs(tool.get("glob", "")):
        args.extend(["--glob", glob])
    # agy lists already delimit each glob, including patterns with spaces.
    includes = event.get("toolCall", {}).get("args", {}).get("Includes", [])
    if isinstance(includes, str):
        includes = list(split_globs(includes))
    if not isinstance(includes, list):
        sys.exit(1)
    for glob in includes:
        # Don't assume agy handles exclusions, leading ./ or case like rg.
        if not isinstance(glob, str) or glob.startswith(("!", "./")):
            sys.exit(1)
        args.extend(["--iglob", glob])

    data = bytearray()
    count = 0
    with subprocess.Popen([*args, "--", target], cwd=root, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as rg:
        try:
            while chunk := rg.stdout.read1(65536):
                count += chunk.count(b"\0")
                data.extend(chunk)
                if count > 10000 or len(data) > 8 * 1024 * 1024:
                    sys.exit(1)
            # rg --files exits 1 on an empty selection, 2 on errors.
            if rg.wait() != (0 if count else 1) or rg.stderr.read(1) or (data and data[-1]):
                sys.exit(1)
        finally:
            if rg.poll() is None:
                rg.kill()

    root = os.fsencode(root)
    for name in data.split(b"\0")[:-1]:
        if not name:
            sys.exit(1)
        lexical = os.path.normpath(os.path.join(root, bytes(name)))
        resolved = os.path.realpath(lexical, strict=True)
        sys.stdout.buffer.write(lexical + b"\0")
        if resolved != lexical:
            sys.stdout.buffer.write(resolved + b"\0")
    sys.stdout.buffer.write(b"\0")  # Only a complete enumeration has an empty final record.


if __name__ == "__main__":
    main()
