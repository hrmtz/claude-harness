#!/usr/bin/env python3
"""The gate must be able to fail. Take a finished run's OUT_DIR (which must
pass), break a copy of it one way at a time, and require summarize.py to fail
on each. Where a break could hide behind a pin, the copy's pins are rewritten
to match the broken bytes, so only the rule under test can catch it. One
break per reviewer reproduction (round 1 and 2) at least.

usage: selftest.py OUT_DIR     (exit 0 = every bad case fails the gate)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import summarize  # noqa: E402

ALLOWED = os.path.join(HERE, "allowed_differences.json")
results = []


def check(name, ok):
    results.append(ok)
    print(("ok   " if ok else "FAIL ") + name, flush=True)


def gate(out, allowed=ALLOWED):
    return subprocess.run([sys.executable, os.path.join(HERE, "summarize.py"), "--out", out, "--allowed", allowed],
                          capture_output=True).returncode


def comps(out):
    return summarize.comparisons(out, [])


def where(out, cid):
    """Directory and side prefix of a comparison id."""
    name, _, twin = cid.partition("@")
    side = "new_fault" if twin else "new"
    if name.startswith("gate/"):
        return os.path.join(out, "calls", name[5:]), side
    test, _, n = name[8:].partition("#")
    dirs = sorted(d for d in os.listdir(os.path.join(out, "capture"))
                  if (summarize.read(os.path.join(out, "capture", d, "test")) or b"unknown").decode() == test)
    return os.path.join(out, "capture", dirs[int(n)]), side


def repin(out, allowed_path, cid):
    """Pin cid to whatever its bytes are now (so only other rules can fail it)."""
    allowed = json.load(open(allowed_path))
    c = next(c for c in comps(out) if c["id"] == cid)
    pin = allowed["pins"].get(cid, {"reason": next(iter(allowed["reasons"]))})
    pin.update(old=summarize.pinform(c["old"]), new=summarize.pinform(c["new"]))
    allowed["pins"][cid] = pin
    json.dump(allowed, open(allowed_path, "w"))


def write(path, data):
    with open(path, "wb") as f:
        f.write(data)


def set_ids(path, fn):
    obj = json.loads(open(path, "rb").read())
    obj["ids"] = fn(obj["ids"] or [])
    write(path, json.dumps(obj).encode())


def mutated(src, name, fn):
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "out")
        shutil.copytree(src, out, symlinks=True, ignore=shutil.ignore_patterns("bin", "go"))
        allowed = os.path.join(tmp, "allowed.json")
        shutil.copy(ALLOWED, allowed)
        fn(out, allowed)
        check(name, gate(out, allowed) != 0)


def pick(src, pred, what):
    for c in comps(src):
        if pred(c):
            return c["id"]
    raise SystemExit(f"selftest: no comparison for {what}")


def main():
    src = sys.argv[1]
    pins = json.load(open(ALLOWED))["pins"]
    kind = summarize.kind
    check("unchanged run passes", gate(src) == 0)

    # H1: same-environment stand-in differences need a blocking @fault twin.
    pinned_sa = pick(src, lambda c: c["standin"] and c["id"] in pins and kind(c["old"]) == "block"
                     and kind(c["new"]) == "allow", "pinned same-env stand-in allow")

    def twin_missing(out, allowed):
        d, _ = where(out, pinned_sa)
        for e in ("out", "err", "rc", "explain"):
            os.remove(os.path.join(d, f"new_fault.{e}"))
    mutated(src, "H1 pinned same-env difference whose @fault twin is missing", twin_missing)

    def twin_allows(out, allowed):
        d, _ = where(out, pinned_sa)
        write(os.path.join(d, "new_fault.out"), b"")
        write(os.path.join(d, "new_fault.err"), b"")
        write(os.path.join(d, "new_fault.rc"), b"0")
        repin(out, allowed, pinned_sa + "@fault")
    mutated(src, "H1 @fault twin allows (bytes pinned)", twin_allows)

    agy_jq = pick(src, lambda c: c["id"].startswith("capture/test_agy_hooks.py") and c["standin"]
                  and c["id"] in pins, "agy jq-fault same-env call")

    def agy_twin_allows(out, allowed):
        d, _ = where(out, agy_jq)
        write(os.path.join(d, "new_fault.out"), b"")
        write(os.path.join(d, "new_fault.rc"), b"0")
        repin(out, allowed, agy_jq + "@fault")
    mutated(src, "H1 agy jq-fault 'echo ok' twin allows (bytes pinned)", agy_twin_allows)

    plain = pick(src, lambda c: c["id"].startswith("gate/") and not c["standin"] and c["equal"]
                 and kind(c["old"]) == "block", "plain blocked gate case")

    def plain_allows(out, allowed):
        d, _ = where(out, plain)
        write(os.path.join(d, "new.out"), b"")
        write(os.path.join(d, "new.err"), b"")
        write(os.path.join(d, "new.rc"), b"0")
        repin(out, allowed, plain)
    mutated(src, "H1 pinned difference old block -> new allow without stand-ins", plain_allows)

    # H2 (round 2): the killed-old pin must pin the new answer too.
    # (its @fault twin: the same-environment answer is already an empty exit 0)
    killed = pick(src, lambda c: c["id"].startswith("capture/") and c["id"].endswith("@fault")
                  and c["old"][0] is None, "killed old call")
    for rc in (b"0", b"1"):
        def new_changed(out, allowed, rc=rc):
            d, side = where(out, killed)
            write(os.path.join(d, side + ".out"), b"")
            write(os.path.join(d, side + ".err"), b"")
            write(os.path.join(d, side + ".rc"), rc)
        mutated(src, f"H2 killed-old call, new changed to empty exit {rc.decode()}", new_changed)

    # H3: every artifact counted.
    cap = pick(src, lambda c: c["id"].startswith("capture/") and c["equal"], "captured call")
    capf = pick(src, lambda c: c["id"].startswith("capture/") and c["id"].endswith("@fault"), "captured twin")
    gate_case = pick(src, lambda c: c["id"].startswith("gate/") and c["equal"], "gate case")
    for label, target, f in (("a captured call's new.out", cap, "new.out"),
                             ("a captured call's old.rc", cap, "old.rc"),
                             ("a captured call's new.explain", cap, "new.explain"),
                             ("a gate case's old.rc", gate_case, "old.rc"),
                             ("a gate case's old.ids", gate_case, "old.ids"),
                             ("a gate case's new.err", gate_case, "new.err")):
        def rm(out, allowed, target=target, f=f):
            d, _ = where(out, target)
            os.remove(os.path.join(d, f))
        mutated(src, "H3 missing " + label, rm)

    def rm_case_dir(out, allowed):
        shutil.rmtree(where(out, gate_case)[0])
    mutated(src, "H3 a started gate case without its directory", rm_case_dir)
    for f in ("go_test.txt", "capture_tests.json", "rules.txt", "cases.jsonl"):
        mutated(src, "H3 missing " + f, lambda out, allowed, f=f: os.remove(os.path.join(out, f)))

    def unmapped(out, allowed):
        write(os.path.join(where(out, capf)[0], "fault.rc"), b"3")
    mutated(src, "H3 stand-in faults.py cannot map (fault.rc 3)", unmapped)

    def go_fail(out, allowed):
        with open(os.path.join(out, "go_test.txt"), "a") as fh:
            fh.write("--- FAIL: TestInjected (0.00s)\n")
    mutated(src, "H3 go test failure", go_fail)

    def shim_fail(out, allowed):
        p = os.path.join(out, "capture_tests.json")
        t = json.load(open(p))
        k = next(iter(t))
        t[k]["shim"]["failures"].append("FAIL: injected")
        json.dump(t, open(p, "w"))
    mutated(src, "H3 a test failing only under the shim", shim_fail)

    # H4: full bytes of stdout and stderr, every exit code.
    allow0 = pick(src, lambda c: c["id"].startswith("gate/") and c["equal"] and c["old"][0] == 0
                  and kind(c["old"]) == "allow", "exit 0 allow")
    refuse2 = pick(src, lambda c: c["id"].startswith("gate/") and c["equal"] and c["old"][0] == 2, "exit 2")

    def stderr0(out, allowed):
        with open(os.path.join(where(out, allow0)[0], "new.err"), "ab") as fh:
            fh.write(b"warning\n")
    mutated(src, "H4 extra stderr on an exit 0 call", stderr0)

    def stderr2(out, allowed):
        p = os.path.join(where(out, refuse2)[0], "new.err")
        write(p, b"note before the refusal line\n" + open(p, "rb").read())
    mutated(src, "H4 exit 2 with a different non-final stderr line", stderr2)

    def fffd(out, allowed):
        p = os.path.join(where(out, refuse2)[0], "new.err")
        write(p, open(p, "rb").read() + b"\xff")
    mutated(src, "H4 a raw 0xff byte", fffd)

    def pin_drift(out, allowed):
        cid = next(iter(pins))
        d, side = where(out, cid)
        with open(os.path.join(d, side + ".out"), "ab") as fh:
            fh.write(b" ")
    mutated(src, "H4 pinned call whose new bytes drift", pin_drift)

    def stale_pin(out, allowed):
        a = json.load(open(allowed))
        a["pins"][gate_case] = {"reason": next(iter(a["reasons"])), "old": [0, None, None], "new": [0, None, None]}
        json.dump(a, open(allowed, "w"))
    mutated(src, "H4 a pin that matches no differing call", stale_pin)

    # H5: totals from the binary's ids; unknown ids fail.
    def bodyfile_generic(out, allowed):
        for c in comps(out):
            if "value.bodyfile" in c["ids"]:
                d, side = where(out, c["id"])
                set_ids(os.path.join(d, side + ".explain"),
                        lambda ids: ["value.leak" if i == "value.bodyfile" else i for i in ids])
    mutated(src, "H5 every value.bodyfile id reported as value.leak", bodyfile_generic)

    def unknown_id(out, allowed):
        d, side = where(out, gate_case)
        set_ids(os.path.join(d, side + ".explain"), lambda ids: ids + ["exec.new-rule"])
    mutated(src, "H5 an id the binary does not list", unknown_id)

    def disagree(out, allowed):
        p = os.path.join(where(out, plain)[0], "old.ids")
        write(p, json.dumps(json.loads(open(p).read()) + ["P01"]).encode())
    mutated(src, "H5 binary ids disagree with today's guard", disagree)

    # M6 (round 2): >= 20 distinct payloads per id.
    def duplicate_payloads(out, allowed):
        p = os.path.join(out, "cases.jsonl")
        rows = [json.loads(l) for l in open(p)]
        jq = [r for r in rows if r["intent"] == "stub.jq" and r["cli"] == "agy-env"]
        for r in jq[1:]:
            r["payload"] = jq[0]["payload"]
        write(p, "".join(json.dumps(r) + "\n" for r in rows).encode())
    mutated(src, "M6 refuse.serialize on fewer than 20 distinct payloads", duplicate_payloads)

    if shutil.which("jq"):
        from ere_lines import command
        cmd, why = command(b'{"tool_input":{"command":"\\udc00 printenv"}}')
        check("ERE lone low surrogate command is kept (U+FFFD)", why is None and cmd == "\ufffd printenv".encode())
        check("ERE jq-rejected payload is listed", command(b'{"tool_input":{"command":"\\ud800"}}')[1] == "jq-rejects")
        check("ERE payload without a command is listed", command(b'{"x":1}')[1] == "no-command")
    print(f"{sum(results)}/{len(results)} selftest checks ok")
    if not all(results):
        sys.exit(1)


if __name__ == "__main__":
    main()
