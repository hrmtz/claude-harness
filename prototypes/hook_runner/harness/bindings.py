"""Seal synthetic 7a artifacts at the producer, before the summary reads them."""
import shutil

import faults
from evidence import encode, parse, require, sha


def prepare(d, data, env, cwd, test, stubs):
    (d / "stdin").write_bytes(data)
    (d / "env").write_bytes(encode(env))
    (d / "cwd").write_text(cwd)
    (d / "test").write_text(test)
    if stubs:
        shutil.copytree(stubs, d / "stubs", symlinks=True)
        fault, unknown = faults.classify(d / "stubs")
        require(not unknown, "unknown-stub")
        require(fault or d.parent.name == "capture", "unmapped-fault")
        # Some tests prepend an empty directory or replace only /bin/sleep's namesake.
        (d / "standin").write_text("yes")
        (d / "fault").write_text(fault or "unchanged")
    (d / "input.sha256").write_text(context(d))


def context(d):
    fields = ("stdin", "env", "cwd", "test")
    parts = {k: sha((d / k).read_bytes()) for k in fields}
    require(parse((d / "env").read_bytes()).get("PATH") and
            (d / "cwd").read_text().startswith("/") and (d / "test").stat().st_size, "empty-context")
    if (d / "standin").is_file():
        require((d / "standin").read_text() == "yes", "standin")
        fault, unknown = faults.classify(d / "stubs")
        require(not unknown and (d / "fault").read_text() == (fault or "unchanged"), "fault")
        parts["fault"] = fault or "unchanged"
        parts["stubs"] = {p.name: [sha(p.read_bytes()), p.stat().st_mode]
                          for p in (d / "stubs").iterdir() if p.is_file()}
    return sha(encode([d.name, parts]))


def stamp(d, side):
    suffixes = ["rc", "out", "err"]
    if side != "old":
        suffixes.append("explain")
    elif d.parent.name == "calls":
        suffixes.append("ids")
    files = {k: sha((d / (side + "." + k)).read_bytes()) for k in suffixes}
    return sha(encode([(d / "input.sha256").read_text(), side, files]))


def seal(d, side):
    (d / (side + ".sha256")).write_text(stamp(d, side))


def verify(d, standin):
    require(context(d) == (d / "input.sha256").read_text(), "input-binding")
    sides = ["old", "new"] + (["new_fault"] if standin else [])
    names = {"stdin", "env", "cwd", "test", "input.sha256"}
    if standin:
        names.update(("standin", "stubs", "fault"))
    if d.parent.name == "calls":
        names.add("old.ids")
    for side in sides:
        names.update(side + "." + k for k in ("rc", "out", "err", "sha256"))
        if side != "old":
            names.add(side + ".explain")
        require(stamp(d, side) == (d / (side + ".sha256")).read_text(), "answer-binding")
    require({p.name for p in d.iterdir()} == names, "unmatched-artifact")


def fault_env(d, env):
    fault = (d / "fault").read_text()
    return env if fault == "unchanged" else dict(env, HARNESS_CHECK_FAULT=fault)


def dump(d, side, result, explanation=None):
    (d / (side + ".out")).write_bytes(result.stdout)
    (d / (side + ".err")).write_bytes(result.stderr)
    (d / (side + ".rc")).write_text(str(result.returncode))
    if side != "old":
        require(explanation.returncode == 0 and not explanation.stderr and explanation.stdout, "explain")
        (d / (side + ".explain")).write_bytes(explanation.stdout)
    seal(d, side)
