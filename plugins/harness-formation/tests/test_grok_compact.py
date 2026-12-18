"""Run the Grok window resolver with disposable user and system configs."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


RESOLVER = Path(__file__).resolve().parents[1] / "lib/grok_compact.py"


class GrokCompact(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.etc = Path(tmp.name) / "etc/grok"
        self.home = Path(tmp.name) / "other grok"
        self.etc.mkdir(parents=True)
        self.home.mkdir()
        self.env = dict(HOME=tmp.name, GROK_HOME=str(self.home), FORMATION_TEST_FIXTURE="1")
        (self.home / "config.toml").write_text(
            'models.default = "grok.1"\nmodel."grok.1".context_window = 200000\n')

    def resolve(self, model="", rc=0):
        result = subprocess.run([sys.executable, "-I", RESOLVER, self.home, model, "100000"],
                                env=self.env, text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, rc, result.stderr)
        if rc:
            self.assertEqual(result.stdout, "")
            self.assertIn("--compact-window", result.stderr)
        return result

    def test_each_layer_checked_before_config(self):
        for directory in (self.etc, self.home):
            for name in ("managed_config.toml", "requirements.toml"):
                path = directory / name
                with self.subTest(path=path):
                    path.write_text('[model."grok.1"]\ncontext_window = 400000\n')
                    error = self.resolve(rc=2).stderr
                    self.assertIn(name, error)
                    self.assertIn("context_window", error)
                    self.assertNotIn("400000", error)
                path.unlink()

    def test_only_selected_model_blocks_cache_fallback(self):
        (self.home / "models_cache.json").write_text(
            '{"models":{"other":{"info":{"context_window":256000}}}}')
        (self.etc / "managed_config.toml").write_text('model."grok.1".description = "test"\n')
        (self.home / "requirements.toml").write_text("model.other.context_window = 500000\n")
        self.assertEqual(self.resolve().stdout, "50 grok.1\n")
        self.env["GROK_DEFAULT_MODEL"] = "other"
        self.resolve(rc=2)
        self.assertEqual(self.resolve("grok.1").stdout, "50 grok.1\n")
        (self.home / "config.toml").unlink()
        self.resolve(rc=2)
        (self.home / "requirements.toml").unlink()
        self.assertEqual(self.resolve().stdout, "39 other\n")

    def test_conditional_settings(self):
        path = self.home / "managed_config.toml"
        for header in ('[[version_overrides]]\nminimum_version = "1.0.0"',
                       '[[campaigns]]\nid = "trial"', '[[experiments]]\nid = "trial"',
                       '[[experiments]]\nid = "trial"\n[experiments.arms.test]'):
            with self.subTest(header=header):
                path.write_text(header + '\nmodel."grok.1".context_window = 400000\n')
                self.assertIn("context_window", self.resolve(rc=2).stderr)
        path.write_text("[experiments]\nenabled = false\n")
        self.assertEqual(self.resolve().stdout, "50 grok.1\n")

    @unittest.skipIf(os.geteuid() == 0, "root can read mode 000")
    def test_unreadable_layer(self):
        path = self.home / "requirements.toml"
        path.touch(mode=0)
        self.assertIn(path.name, self.resolve(rc=2).stderr)

    def test_bad_layers_do_not_leak_contents_or_block_on_fifo(self):
        path = self.etc / "requirements.toml"
        for data in (b"[broken-content", b"\xff", b"model = 1", b'model."grok.1" = false',
                     b"version_overrides = [1]", b"[[experiments]]\narms = 1"):
            with self.subTest(data=data):
                path.write_bytes(data)
                error = self.resolve(rc=2).stderr
                self.assertIn(path.name, error)
                self.assertNotIn("broken-content", error)
        path.unlink()
        path.symlink_to("missing")
        self.assertIn(path.name, self.resolve(rc=2).stderr)
        path.unlink()
        os.mkfifo(path)
        self.assertIn(path.name, self.resolve(rc=2).stderr)


if __name__ == "__main__":
    unittest.main()
