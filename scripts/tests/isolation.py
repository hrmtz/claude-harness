"""Scratch environment for tests that deploy or restore hook wiring.

Every location such a test can write is derived from HOME, CODEX_HOME,
KIMI_CODE_HOME and CLAUDE_CONFIG_DIR. All four are replaced by directories
inside a fresh temporary directory before anything runs, and setup fails
closed if any of them would point elsewhere. HARNESS_TEST_ROOT makes the sync
and the state helper refuse to delete or replace anything outside it.
"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

VARS = ("HOME", "CODEX_HOME", "KIMI_CODE_HOME", "CLAUDE_CONFIG_DIR")


def inside(path: Path | str, root: Path | str) -> bool:
    return (os.path.realpath(path) + os.sep).startswith(os.path.realpath(root) + os.sep)


def assert_inside(path: Path | str, root: Path | str) -> None:
    if not inside(path, root):
        raise AssertionError(f"refusing to touch {path}: outside the test directory {root}")


def scratch_env(root: Path) -> dict[str, str]:
    """Environment with all four locations under root/home; raises unless every one is inside root."""
    root = Path(root)
    home = root / "home"
    env = {**os.environ, "HOME": str(home),
           "CODEX_HOME": str(home / ".codex"), "KIMI_CODE_HOME": str(home / ".kimi-code"),
           "CLAUDE_CONFIG_DIR": str(home / ".claude"), "HARNESS_TEST_ROOT": str(root)}
    for name in VARS:
        assert_inside(env[name], root)
    return env


class IsolatedTestCase(unittest.TestCase):
    """Moves the four locations into a fresh temporary directory before each test runs.

    The patch is on this process's environment, so every subprocess the test
    starts, git setup included, inherits the scratch values unless it is given
    its own scratch_env.
    """

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.iso_root = Path(scratch.name).resolve()
        assert_inside(self.iso_root, tempfile.gettempdir())
        env = scratch_env(self.iso_root)
        patcher = mock.patch.dict(os.environ, {k: env[k] for k in (*VARS, "HARNESS_TEST_ROOT")})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in VARS:
            assert_inside(os.environ[name], self.iso_root)
