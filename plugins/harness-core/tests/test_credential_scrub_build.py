#!/usr/bin/env python3
"""Exercise the manifest builder and both wrappers using only synthetic data."""
import hmac
import json
from pathlib import Path
import secrets
import shlex
import subprocess
import sys
import tempfile
import unittest


HOOKS = Path(__file__).resolve().parents[1] / "hooks"
BUILD = HOOKS / "credential_scrub_build.py"
ALL = HOOKS / "credential_scrub_build_all.sh"
EDIT = HOOKS / "sops_edit_wrapper.sh"
SCALAR = "ENC[AES256_GCM,data:synthetic,type:str]"
META = """sops:
    age:
        - recipient: synthetic
          enc: |
            synthetic metadata
    version: 3.9.4
"""
FLAT = f"# fixture\nSERVICE_TOKEN: {SCALAR}\n" + META
MIXED = (f"lower: {SCALAR}\ndotted.name: {SCALAR}\ndash-name: {SCALAR}\n"
         "EMPTY: \"\"\nOMIT_TOKEN: ''\n" + FLAT)


class ScrubBuildTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.sources = self.home / "team's files"
        self.sources.mkdir()
        self.source = self.sources / "service.enc.yaml"
        self.state = self.home / ".claude/state/credential_scrub"
        self.manifest = self.state / "manifest/service.enc.scrub.json"
        self.log = self.state.parent / "hook_logs/hooks.log"
        self.calls = self.home / "calls"
        self.values = {name: secrets.token_hex(12) for name in
                       ("SERVICE_TOKEN", "CONFIG", "OMIT_TOKEN")}
        self.env = dict(HOME=tmp.name, TMPDIR=tmp.name, BUILD_PY=str(BUILD),
                        SECRETS_DIR=str(self.sources), PATH=f"{tmp.name}:/usr/bin:/bin")
        # All child interpreters, including the one launched by fake sops, skip site packages.
        python = self.home / "python3"
        python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -S "$@"\n')
        python.chmod(0o700)
        sops = self.home / "sops"
        sops.write_text("#!/usr/bin/env python3\n" + f"values = {self.values!r}\n" + r'''
import os, subprocess, sys
from pathlib import Path

action, source, *args = sys.argv[1:]
with (Path.home() / "calls").open("a") as calls:
    print(action, Path(source).name, file=calls)
if action == "edit":
    os.utime(source, (1000000000, 1000000000))
    sys.exit(0)
if action != "exec-env" or len(args) != 1:
    sys.exit(91)
if os.environ.get("SWAP_SOURCE"):
    path = Path(os.environ["SWAP_SOURCE"])
    original = path.read_bytes()
    path.write_text("NESTED:\n  - changed\n")
    if (Path(source).read_bytes() != original or Path(source).stat().st_mode & 0o077
            or Path(source).parent.stat().st_mode & 0o077):
        (Path.home() / "unsafe_export").touch()
os.environ.update(values)
print(values["SERVICE_TOKEN"])
print(values["CONFIG"], file=sys.stderr)
if os.environ.get("FAIL_EXPORT"):
    sys.exit(23)
child = subprocess.run(["/bin/sh", "-c", args[0]], capture_output=True)
# Check the child's streams even if the wrapper suppresses both.
if any(v.encode() in child.stdout + child.stderr for v in values.values()):
    (Path.home() / "leak").touch()
    sys.exit(92)
sys.exit(child.returncode)
''')
        sops.chmod(0o700)

    def invoke(self, *args, rc=0):
        result = subprocess.run(args, env=self.env, cwd=self.home, capture_output=True)
        output = result.stdout + result.stderr
        for path in (self.log, self.manifest):
            if path.exists():
                output += path.read_bytes()
        self.assertFalse(any(v.encode() in output for v in self.values.values()))
        self.assertFalse((self.home / "leak").exists())
        self.assertFalse(list(self.home.glob("credential_scrub_build.*")))
        self.assertEqual(result.returncode, rc)
        return result

    def init_salt(self):
        self.invoke("python3", BUILD, "--init-salt")

    def test_build_and_check_without_yaml(self):
        probe = self.invoke("python3", "-c", "import yaml", rc=1)
        self.assertIn(b"ModuleNotFoundError", probe.stderr)
        self.source.write_text(FLAT)
        check = self.invoke("/bin/bash", ALL, "--check", rc=1)
        self.assertIn(b"missing: 1", check.stdout)
        self.assertFalse(self.calls.exists())
        self.init_salt()
        self.invoke("/bin/bash", ALL)
        self.assertEqual(self.calls.read_text().splitlines(), ["exec-env service.enc.yaml"])
        self.assertEqual(list(self.manifest.parent.iterdir()), [self.manifest])
        self.assertEqual(self.manifest.stat().st_mode & 0o777, 0o600)
        doc = json.loads(self.manifest.read_text())
        self.assertEqual((doc["format_version"], doc["algorithm"]), (1, "sha256-hmac"))
        value = self.values["SERVICE_TOKEN"].encode()
        digest = hmac.digest((self.state / "salt.bin").read_bytes(), value, "sha256")
        self.assertEqual(doc["entries"], [dict(key="SERVICE_TOKEN", byte_length=len(value),
                                               hmac=digest.hex(), extracted_from="strong_keyword")])
        self.assertIn("build_ok", self.log.read_text())
        self.invoke("/bin/bash", ALL, "--check")
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)
        report = self.invoke("python3", BUILD, "--check-staleness")
        self.assertIn(self.manifest.name.encode(), report.stdout)

    def test_mixed_flat_file_preserves_coverage_and_reports_gaps(self):
        self.init_salt()
        self.source.write_text(MIXED)
        built = self.invoke("/bin/bash", ALL, rc=1)
        self.assertIn(b"built: 1  failed: 0", built.stdout)
        self.assertEqual(self.calls.read_text().splitlines(), ["exec-env service.enc.yaml"])
        doc = json.loads(self.manifest.read_text())
        self.assertEqual([e["key"] for e in doc["entries"]], ["SERVICE_TOKEN"])
        self.assertEqual(len(doc["skipped"]), 5)
        check = self.invoke("/bin/bash", ALL, "--check", rc=1)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)
        rotate = self.invoke("/bin/bash", EDIT, self.source)
        self.assertIn(b"1 hashed, 5 skipped", rotate.stdout)
        self.env["SERVICE_TOKEN"] = self.values["SERVICE_TOKEN"]
        direct = self.invoke("python3", BUILD, "--source-file", self.source)
        dry = self.invoke("python3", BUILD, "--source-file", self.source, "--dry-run")
        self.assertIn(b"1 hashed, 5 skipped", direct.stdout)
        for result in (built, check, rotate):
            self.assertIn(b"NO HMAC COVERAGE", result.stderr)
        for output in (built.stderr, check.stderr, rotate.stderr, direct.stderr, self.log.read_bytes()):
            self.assertIn(b"3 keys skipped: name not an identifier", output)
            self.assertIn(b"2 keys skipped: empty value", output)
        for name in (b"lower", b"dotted.name", b"dash-name", b"EMPTY", b"OMIT_TOKEN"):
            for output in (built.stdout, built.stderr, check.stdout, check.stderr, rotate.stdout,
                           rotate.stderr, direct.stdout, direct.stderr, dry.stdout, self.log.read_bytes(),
                           self.manifest.read_bytes()):
                self.assertNotIn(name, output)

    def test_classify_explains_only_structure_and_physical_lines(self):
        prefix = "# comment\n\n" + f"uncovered.key: {SCALAR}\n"
        cases = [
            ("sensitive:\n  NESTED: sensitive\n", "nested mapping", 0),
            ("sensitive:\n  - sensitive\n", "list", 0),
            ("sensitive: [sensitive]\n", "list", 0),
            ("sensitive: |-\n  sensitive\n", "block scalar", 2),
            (f"sensitive: !tag {SCALAR}\n", "tag", 2),
            (f"sensitive: &anchor {SCALAR}\n", "anchor", 2),
            ("sensitive: *alias\n", "alias", 2),
            (f"uncovered.key: {SCALAR}\n", "duplicate key", 2),
            ("sensitive: plain\n", "unsupported scalar", 2),
        ]
        for row, reason, rc in cases:
            with self.subTest(reason=reason):
                self.source.write_text(prefix + row + META)
                result = self.invoke("python3", BUILD, "--classify", self.source, "--explain", rc=rc)
                self.assertEqual(result.stdout.strip(), b"nested" if rc == 0 else b"")
                self.assertEqual(result.stderr.strip(), f"line 4: {reason}".encode())
                self.invoke("/bin/bash", ALL, rc=1)
        self.source.write_text(MIXED)
        self.assertEqual(self.invoke("python3", BUILD, "--classify", self.source).stdout, b"flat\n")
        explained = self.invoke("python3", BUILD, "--classify", self.source, "--explain")
        self.assertEqual(explained.stdout, b"flat\n")
        self.assertIn(b"3 keys skipped: name not an identifier", explained.stderr)
        self.assertIn(b"2 keys skipped: empty value", explained.stderr)
        self.assertFalse(self.calls.exists())
        self.assertFalse(self.state.exists())
        self.assertFalse(self.log.exists())

    def test_reader_redacts_built_canary(self):
        self.init_salt()
        self.source.write_text(MIXED)
        self.invoke("/bin/bash", ALL, rc=1)
        self.env["CANARY"] = self.values["SERVICE_TOKEN"]
        result = self.invoke("python3", "-c", """
import os, sys
sys.path.insert(0, sys.argv[1])
import credential_scrub as scrub
by_length, algorithm = scrub.load_manifests()
assert algorithm == "sha256-hmac"
text = "before " + os.environ["CANARY"] + " after"
hits, complete = scrub.scan_output(text.encode(), by_length, scrub.load_salt(), algorithm)
assert complete and len(hits) == 1 and hits[0][1] == ["SERVICE_TOKEN"]
clean, count = scrub.redact_string(text, [hits[0][0]])
assert count == 1
print(clean)
""", HOOKS)
        self.assertEqual(result.stdout, b"before <REDACTED> after\n")

    def test_simple_key_and_file_limits(self):
        classify = ("python3", BUILD, "--classify", self.source, "--explain")
        for length in (65, 1024):
            self.source.write_text("K" * length + f": {SCALAR}\n" + FLAT)
            result = self.invoke(*classify)
            self.assertEqual(result.stdout, b"flat\n")
            self.assertEqual(result.stderr, b"1 key skipped: name not an identifier\n")
        self.source.write_text("K" * 1025 + f": {SCALAR}\n" + FLAT)
        self.assertEqual(self.invoke(*classify, rc=2).stderr, b"line 1: invalid mapping entry\n")
        self.source.write_text(FLAT + "#" * (1024 * 1024))
        self.assertEqual(self.invoke(*classify, rc=2).stderr, b"file too large\n")
        self.source.unlink()
        self.source.symlink_to(self.sources / "missing")
        self.assertEqual(self.invoke(*classify, rc=2).stderr, b"symlink\n")
        self.assertFalse(self.calls.exists())

    def test_yaml_boolean_and_null_names_are_coverage_gaps(self):
        self.init_salt()
        names = ("TRUE", "FALSE", "NULL", "ON", "OFF", "YES", "NO", "Y", "N", "~")
        self.source.write_text("".join(f"{key}: {SCALAR}\n" for key in names) + FLAT)
        built = self.invoke("/bin/bash", ALL, rc=1)
        self.assertIn(b"1 hashed, 10 skipped", built.stdout)
        doc = json.loads(self.manifest.read_text())
        self.assertEqual([e["key"] for e in doc["entries"]], ["SERVICE_TOKEN"])
        self.assertEqual(doc["skipped"], [{"reason": "yaml_boolean_or_null"}] * len(names))
        check = self.invoke("/bin/bash", ALL, "--check", rc=1)
        rotate = self.invoke("/bin/bash", EDIT, self.source)
        for result in (built, check, rotate):
            self.assertIn(b"NO HMAC COVERAGE", result.stderr)
            self.assertNotIn(b"not_in_env", result.stdout + result.stderr)
        for output in (built.stderr, check.stderr, rotate.stderr, self.log.read_bytes()):
            self.assertIn(b"10 keys skipped: name looks like a YAML boolean or null", output)

    def test_exclude_precedes_json_and_pem_extraction(self):
        self.init_salt()
        self.source.write_text(f"CONFIG: {SCALAR}\nOMIT_TOKEN: {SCALAR}\n" + FLAT)
        self.env["CONFIG"] = json.dumps({"access_token": self.values["CONFIG"]})
        self.env["OMIT_TOKEN"] = "-----BEGIN DATA-----\n" + self.values["OMIT_TOKEN"] + "\n-----END DATA-----"
        self.env["SERVICE_TOKEN"] = self.values["SERVICE_TOKEN"]
        self.invoke("python3", BUILD, "--source-file", self.source)
        before = json.loads(self.manifest.read_text())
        self.assertEqual([e["extracted_from"] for e in before["entries"]],
                         ["json_field:access_token", "pem_body", "strong_keyword"])
        (self.sources / "service.scrub.yaml").write_text(
            "include: [CONFIG, OMIT_TOKEN]\nexclude: [CONFIG, OMIT_TOKEN]\n")
        self.invoke("python3", BUILD, "--source-file", self.source)
        after = json.loads(self.manifest.read_text())
        self.assertEqual([e["key"] for e in after["entries"]], ["SERVICE_TOKEN"])
        self.assertEqual([s["reason"] for s in after["skipped"]], ["explicit_exclude"] * 2)

    def test_export_uses_private_copy_and_rejects_changed_source(self):
        self.init_salt()
        self.source.write_text(FLAT)
        self.invoke("/bin/bash", ALL)
        previous = self.manifest.read_bytes()
        self.env["SWAP_SOURCE"] = str(self.source)
        for args in ((ALL,), (EDIT, self.source)):
            with self.subTest(wrapper=args[0].name):
                self.source.write_text(FLAT)
                self.invoke("/bin/bash", *args, rc=1)
                self.assertFalse((self.home / "unsafe_export").exists())
                self.assertEqual(self.source.read_text(), "NESTED:\n  - changed\n")
                self.assertEqual(self.manifest.read_bytes(), previous)
                self.assertEqual(list(self.home.rglob("*.enc.yaml")), [self.source])

    def test_rotate_reports_builder_counts_and_failure_class(self):
        self.init_salt()
        self.source.write_text(f"CONFIG: {SCALAR}\n" + FLAT)
        result = self.invoke("/bin/bash", EDIT, self.source)
        self.assertIn(b"1 hashed, 1 skipped", result.stdout)
        self.source.write_text(FLAT)
        (self.sources / "service.scrub.yaml").write_text("exclude: invalid\n")
        failure = self.invoke("/bin/bash", EDIT, self.source, rc=1)
        self.assertIn(b"ValueError", failure.stderr)
        self.assertNotIn(b"1 hashed", failure.stdout)

    def test_unsafe_shapes_never_reach_sops(self):
        nested = [f"service:\n  SERVICE_TOKEN: {SCALAR}\n", f"LIST:\n  - {SCALAR}\n",
                  f"~:\n  - {SCALAR}\n", f"TRUE:\n  NESTED: {SCALAR}\n",
                  "MAPPING: {inner: value}\n", "LIST: [one, two]\n"]
        unreadable = [
            "broken\n", "SERVICE_TOKEN:\n", "SERVICE_TOKEN: [unfinished\n", f"- {SCALAR}\n",
            f"~other: {SCALAR}\n", f"YES: !tag {SCALAR}\n",
            f"  SERVICE_TOKEN: {SCALAR}\n", f"TEXT: |\n  SERVICE_TOKEN: {SCALAR}\n",
            f"TEXT: >-\n  SERVICE_TOKEN: {SCALAR}\n", f"SERVICE_TOKEN: &a {SCALAR}\n",
            f"SERVICE_TOKEN: {SCALAR}\nSERVICE_TOKEN: {SCALAR}\n",
            f"SERVICE_TOKEN: {SCALAR}\n  OTHER: {SCALAR}\n", "SERVICE_TOKEN: plain\n",
            f"SERVICE_TOKEN: {SCALAR}\n---\n", FLAT + "OTHER:\n  nested: value\n",
            FLAT + "  # comment\u0085OTHER: [one]\n", "",
        ]
        for index, text in enumerate(nested + unreadable):
            (self.sources / f"{index}.enc.yaml").write_text(text + META)
        self.source.write_text(f"SERVICE_TOKEN: {SCALAR}\n")  # missing metadata
        result = self.invoke("/bin/bash", ALL, rc=1)
        self.assertIn(f"complex-type: {len(nested)}  unreadable: {len(unreadable)+1}".encode(),
                      result.stdout)
        self.assertFalse(self.calls.exists())

    def test_classifier_process_failure_is_not_flat(self):
        self.source.write_text(FLAT)
        broken = self.home / "broken.py"
        broken.write_text("print('flat')\nraise SystemExit(1)\n")
        self.env["BUILD_PY"] = str(broken)
        self.assertIn(b"unreadable: 1", self.invoke("/bin/bash", ALL, rc=1).stdout)
        self.assertFalse(self.calls.exists())

    def test_sidecar_in_both_wrappers_and_failed_refresh(self):
        self.init_salt()
        self.source.write_text(f"CONFIG: {SCALAR}\nOMIT_TOKEN: {SCALAR}\n"
                               "SERVICE_TOKEN: ENC[AES256_GCM,data:a,iv:b,tag:c,type:str]\n" + META)
        sidecar = self.sources / "service.scrub.yaml"
        sidecar.write_text("include: [CONFIG, 'OMIT_TOKEN'] # pin\nexclude:\n  - OMIT_TOKEN\n")
        self.invoke("/bin/bash", ALL)
        doc = json.loads(self.manifest.read_text())
        self.assertEqual([e["key"] for e in doc["entries"]], ["CONFIG", "SERVICE_TOKEN"])
        self.assertEqual(doc["skipped"], [dict(key="OMIT_TOKEN", reason="explicit_exclude")])
        sidecar.write_text('include:\n- "CONFIG"\nexclude: [SERVICE_TOKEN, OMIT_TOKEN]\n')
        self.invoke("/bin/bash", EDIT, self.source)
        saved = self.manifest.read_bytes()
        self.assertEqual([e["key"] for e in json.loads(saved)["entries"]], ["CONFIG"])
        sidecar.write_text("exclude: " + self.values["CONFIG"] + "\n")
        self.invoke("/bin/bash", ALL, rc=1)
        self.assertIn("include_manifest_parse_error", self.log.read_text())
        self.assertEqual(self.manifest.read_bytes(), saved)

    def test_edit_rejects_nested_before_export(self):
        self.source.write_text(f"service:\n  SERVICE_TOKEN: {SCALAR}\n" + META)
        self.invoke("/bin/bash", EDIT, self.source, rc=1)
        self.assertEqual(self.calls.read_text().splitlines(), ["edit service.enc.yaml"])

    def test_ambient_collision_refused(self):
        self.init_salt()
        self.source.write_text(FLAT)
        self.env["SERVICE_TOKEN"] = self.values["SERVICE_TOKEN"]
        self.invoke("/bin/bash", ALL, rc=1)
        self.assertFalse(self.calls.exists())
        baseline = self.home / "baseline"
        baseline.write_text("SERVICE_TOKEN\n")
        result = self.invoke("python3", BUILD, "--source-file", self.source,
                             "--baseline-env-file", baseline, rc=1)
        self.assertEqual(result.stderr.strip(), b"build failed: AmbientEnvCollision")
        self.assertFalse(self.manifest.exists())

    def test_failed_export_is_silent(self):
        self.source.write_text(FLAT)
        self.env["FAIL_EXPORT"] = "1"
        self.env["status"] = self.values["CONFIG"]
        self.invoke("/bin/bash", ALL, rc=1)
        self.invoke("/bin/bash", EDIT, self.source, rc=23)
        self.assertFalse(self.manifest.exists())

    def test_no_downgrade_or_yaml_output(self):
        self.init_salt()
        self.source.write_text(FLAT)
        self.invoke("python3", BUILD, "--source-file", self.source,
                    "--algorithm", "blake3-keyed", rc=2)
        self.invoke("python3", BUILD, "--source-file", self.source,
                    "--output", "bad.scrub.yaml", rc=2)
        self.assertFalse(self.manifest.exists())
        self.assertFalse((self.home / "bad.scrub.yaml").exists())


if __name__ == "__main__":
    unittest.main()
