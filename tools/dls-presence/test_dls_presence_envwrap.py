"""Tests for tools/dls-presence/envwrap.py, run as a subprocess.

Expected values are derived from reading envwrap.py and from the inputs written here:
- later duplicate keys override earlier ones (`values[key] = val`)
- matching outer single or double quotes are stripped
- `export KEY=...` lines have the prefix removed
- a missing env file is ignored and the command still runs
- a key already present in the process environment wins over the env file
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ENVWRAP = Path(__file__).resolve().parent / "envwrap.py"
PRINT_ENV = "import json,os;print(json.dumps(dict(os.environ)))"


class EnvwrapTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmpdir = Path(tmp.name)
        self.envfile = self.tmpdir / "test.env"

    def run_wrapper(self, envfile, extra_env=None):
        env = os.environ.copy()
        for key in list(env):
            if key.startswith("DLS_ENVWRAP_TEST_"):
                del env[key]
        if extra_env:
            env.update(extra_env)
        result = subprocess.run(
            [sys.executable, str(ENVWRAP), str(envfile), sys.executable, "-c", PRINT_ENV],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        return json.loads(result.stdout)

    def test_duplicate_key_later_value_wins(self):
        self.envfile.write_text(
            "DLS_ENVWRAP_TEST_DUP=first\nDLS_ENVWRAP_TEST_DUP=second\n",
            encoding="utf-8",
        )
        env = self.run_wrapper(self.envfile)
        self.assertEqual(env.get("DLS_ENVWRAP_TEST_DUP"), "second")

    def test_quoted_values(self):
        self.envfile.write_text(
            'DLS_ENVWRAP_TEST_DQ="double quoted value"\n'
            "DLS_ENVWRAP_TEST_SQ='single quoted value'\n"
            'DLS_ENVWRAP_TEST_UNQ=plain value\n'
            'DLS_ENVWRAP_TEST_APO=it"s fine\n',
            encoding="utf-8",
        )
        env = self.run_wrapper(self.envfile)
        self.assertEqual(env.get("DLS_ENVWRAP_TEST_DQ"), "double quoted value")
        self.assertEqual(env.get("DLS_ENVWRAP_TEST_SQ"), "single quoted value")
        self.assertEqual(env.get("DLS_ENVWRAP_TEST_UNQ"), "plain value")
        self.assertEqual(env.get("DLS_ENVWRAP_TEST_APO"), 'it"s fine')

    def test_export_lines(self):
        self.envfile.write_text(
            "export DLS_ENVWRAP_TEST_EXPORT=exported\n"
            "export   DLS_ENVWRAP_TEST_EXPORT_SPACED=spaced\n"
            "DLS_ENVWRAP_TEST_PLAIN=plain\n",
            encoding="utf-8",
        )
        env = self.run_wrapper(self.envfile)
        self.assertEqual(env.get("DLS_ENVWRAP_TEST_EXPORT"), "exported")
        self.assertEqual(env.get("DLS_ENVWRAP_TEST_EXPORT_SPACED"), "spaced")
        self.assertEqual(env.get("DLS_ENVWRAP_TEST_PLAIN"), "plain")

    def test_missing_env_file_ignored(self):
        missing = self.tmpdir / "does-not-exist.env"
        env = self.run_wrapper(
            missing,
            extra_env={"DLS_ENVWRAP_TEST_MARKER": "present"},
        )
        self.assertEqual(env.get("DLS_ENVWRAP_TEST_MARKER"), "present")
        self.assertNotIn("DLS_ENVWRAP_TEST_FROM_FILE", env)

    def test_process_environment_wins_over_env_file(self):
        self.envfile.write_text(
            "DLS_ENVWRAP_TEST_EXISTING=from_file\n"
            "DLS_ENVWRAP_TEST_ONLY_FILE=from_file\n",
            encoding="utf-8",
        )
        env = self.run_wrapper(
            self.envfile,
            extra_env={"DLS_ENVWRAP_TEST_EXISTING": "from_process"},
        )
        self.assertEqual(env.get("DLS_ENVWRAP_TEST_EXISTING"), "from_process")
        self.assertEqual(env.get("DLS_ENVWRAP_TEST_ONLY_FILE"), "from_file")


if __name__ == "__main__":
    unittest.main()
