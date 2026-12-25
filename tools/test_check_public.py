"""Regression tests for tools/check_public.py.

Run: python3 -m unittest -v tools/test_check_public.py
"""
import contextlib
import io
import os
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import check_public  # noqa: E402
from check_public import AGENT_FILE, infra_host_pattern, load_private_hosts, scan_text  # noqa: E402


def kinds(text):
    return [kind for _, kind, _ in scan_text(text)]


class PublicDataTests(unittest.TestCase):
    def test_infra_hostname_fails_only_in_agent_files(self):
        pattern = infra_host_pattern(["hostone", "hosttwo"])
        line = "deploy on hostone, build on HostTwo"
        self.assertEqual(len(list(scan_text(line, agent_file=True, infra_host=pattern))), 2)
        self.assertEqual(list(scan_text(line, infra_host=pattern)), [])

    def test_infra_hostname_rule_is_off_without_a_list(self):
        self.assertIsNone(infra_host_pattern([]))
        self.assertEqual(list(scan_text("deploy on hostone", agent_file=True)), [])

    def test_infra_hostname_matches_whole_words_only(self):
        pattern = infra_host_pattern(["hostone"])
        self.assertEqual(list(scan_text("hostones and ahostone", agent_file=True, infra_host=pattern)), [])

    def test_private_host_list_loading(self):
        self.assertEqual(load_private_hosts({}, hosts_file=None), [])
        self.assertEqual(load_private_hosts({"C4_PRIVATE_HOSTS": " b, a ,,b"}, hosts_file=None), ["a", "b"])

    def test_agent_file_paths(self):
        for path in ("CLAUDE.md", "sub/AGENTS.md", ".github/copilot-instructions.md", ".claude/x.md",
                     "docs/GEMINI.md", ".cursorrules"):
            self.assertTrue(AGENT_FILE.search(path), path)
        for path in ("README.md", "NOTCLAUDE.md", "docs/claude.txt", "src/agents.lua"):
            self.assertFalse(AGENT_FILE.search(path), path)

    def test_private_ipv4_fails(self):
        # Split literals so this test file does not itself trip the repo scan.
        self.assertIn("private IPv4 address", kinds("host 192.168." + "1.20"))
        self.assertIn("private IPv4 address", kinds("host 10.1." + "2.3"))
        self.assertIn("private IPv4 address", kinds("host 172.20." + "0.9"))

    def test_private_ipv4_url_fails(self):
        cases = [
            "http://192.168." + "1.20/path",
            "http://192.168." + "1.0/24",
            "https://user@10.0." + "0.0/8",
            "192.168." + "1.0/path",
            "192.168." + "1.0/24/api",
        ]
        for sample in cases:
            with self.subTest(sample=sample):
                self.assertIn("private IPv4 address", kinds(sample))

    def test_private_ipv4_host_prefix_fails(self):
        cases = [
            "10.1." + "2.3/24",
            "inet 192.168." + "7.42/24",
            "host 192.168." + "7.42/32",
            "host 192.168." + "1.0/32",
        ]
        for sample in cases:
            with self.subTest(sample=sample):
                self.assertIn("private IPv4 address", kinds(sample))

    def test_documentation_and_loopback_pass(self):
        self.assertEqual(kinds("host 192.0.2.10"), [])
        self.assertEqual(kinds("host 198.51.100.20"), [])
        self.assertEqual(kinds("host 127.0.0.1"), [])
        self.assertEqual(kinds("network 10.0.0.0/8"), [])
        self.assertEqual(kinds("network 192.168.1.0/24"), [])
        self.assertEqual(kinds("subnet 172.16.0.0/12."), [])

    def test_personal_paths_fail(self):
        self.assertIn("personal home path", kinds("/home/" + "alice/config.json"))
        self.assertIn("personal Windows home path", kinds(r"C:\Users" + r"\Alice\file.txt"))

    def test_home_under_a_parent_path_fails(self):
        # /home stays unanchored: a personal home below another directory is still a leak.
        cases = (
            "/var/" + "home/alice/x",
            "/export/" + "home/bob",
            "/mnt/data/" + "home/alice",
            "~/" + "home/alice",
        )
        for sample in cases:
            with self.subTest(sample=sample):
                self.assertEqual(kinds(sample), ["personal home path"])

    def test_home_under_a_parent_path_placeholders_pass(self):
        self.assertEqual(kinds("/var/home/user/x"), [])
        self.assertEqual(kinds("/export/home/$USER"), [])
        self.assertEqual(kinds("/mnt/data/home/runner/work"), [])

    def test_forward_slash_windows_home_fails(self):
        self.assertEqual(
            kinds("C:/Users" + "/Alice/file.txt"),
            ["personal Windows home path"],
        )

    def test_macos_home_fails(self):
        self.assertIn("personal home path", kinds("/Users/" + "alice/config.json"))

    def test_root_home_fails(self):
        cases = (
            "/" + "root/.ssh/id_rsa",
            "cd /" + "root",
            'homePath = "/' + 'root"',
            "cat </" + "root",
        )
        for sample in cases:
            with self.subTest(sample=sample):
                self.assertIn("personal home path", kinds(sample))

    def test_placeholder_paths_pass(self):
        self.assertEqual(kinds("/home/user/config.json"), [])
        self.assertEqual(kinds("/home/$USER/config.json"), [])
        self.assertEqual(kinds("/Users/user/config.json"), [])
        self.assertEqual(kinds("/Users/$USER/config.json"), [])
        self.assertEqual(kinds("/Users/<user>/config.json"), [])
        self.assertEqual(kinds("$HOME/config.json"), [])
        self.assertEqual(kinds(r"C:\Users\<user>\file.txt"), [])
        self.assertEqual(kinds(r"C:\Users\Public\file.txt"), [])
        self.assertEqual(kinds("C:/Users/<user>/file.txt"), [])
        self.assertEqual(kinds("C:/Users/Public/file.txt"), [])
        self.assertEqual(kinds('ROOT="${BUILD_DIR}/root"'), [])
        self.assertEqual(kinds("root/root"), [])
        self.assertEqual(kinds("/rootfs/etc"), [])
        self.assertEqual(kinds('<root status_code="200"></root>'), [])

    def test_credentials_fail(self):
        self.assertIn("credential-like token", kinds("token ghp_" + "a" * 30))
        self.assertIn("credential-like token", kinds("AKIA" + "A" * 16))
        self.assertIn("credential-like token", kinds("-----BEGIN " + "RSA PRIVATE KEY-----"))

    def test_mac_address_fails_without_full_value(self):
        # Split literals so this test file does not itself trip the repo scan.
        cases = (
            "bulb 3C:5A:B4:" + "12:34:56 is online",
            "bulb 3c-5a-b4-" + "12-34-56",
            "mac:3c:5a:b4:" + "12:34:56",
            "<default>3C5AB4" + "123456</default>",
            "oven `3C5AB4" + "123456` (online)",
            'local MAC = "3c5ab4' + '123456"',
            'bulbMac = "3c5ab4' + '123456"',
            '["Appliance ID"] = "3c5ab4' + '123456"',
            '"applianceId": "3c5ab4' + '123456"',
            "mac 305090" + "123456",
            "Bulb MACs: 3c5ab4" + "123456",
            '"macaddress": "3c5ab4' + '123456"',
            "macaddr=3c5ab4" + "123456",
            "macAddress = 3c5ab4" + "123456",
            "uuid 2FAC1234-31F8-11B4-A222-3C5AB4" + "123456",
            "MAC in uuid 2fac1234-31f8-11b4-a222-3c5ab4" + "123456",
            'local appId = "3c5ab4' + '123456"',
            "<default>3c5ab4" + "123456</default>",
        )
        for sample in cases:
            with self.subTest(sample=sample):
                results = list(scan_text(sample))
                self.assertEqual([kind for _, kind, _ in results], ["device MAC address"])
                self.assertLessEqual(len(results[0][2]), 9)

    def test_placeholder_macs_pass(self):
        for sample in ("aa:bb:cc:dd:ee:ff", "aa:bb:cc:dd:ee:01", "00:00:5E:00:53:0A", "MAC 00005E005301",
                       "ff:ff:ff:ff:ff:ff", "20:F8:5E:00:00:11", 'local MAC = "d073d5010203"'):
            with self.subTest(sample=sample):
                self.assertEqual(kinds(sample), [])

    def test_mac_lookalikes_pass(self):
        cases = (
            "from 12:05:35-12:05:50",
            "commit 3c5ab4" + "123456",
            "machine image 3c5ab4" + "123456",
            "stamp 202612251155",
            "macOS image 3c5ab4" + "123456",
            "0000180F-0000-1000-8000-00805F9B34FB",
            'appId = "0000180f-0000-1000-8000-00805f9b34fb"',
            "<default>0000180F-0000-1000-8000-00805F9B34FB</default>",
            "GUID 258EAFA5-E914-47DA-95CA-C5AB0DC85B11",
            "appliance id 258eafa5-e914-47da-95ca-c5ab0dc85b11",
            "sha256 " + "3C5AB4" + "123456" + "3C5AB4",
            "fingerprint 3C:5A:B4:12:34:56:78:9A:BC:DE",
        )
        for sample in cases:
            with self.subTest(sample=sample):
                self.assertEqual(kinds(sample), [])

    def test_normal_text_passes(self):
        self.assertEqual(kinds("The bridge listens on port 8788 and returns JSON."), [])

    def test_git_files_fails_closed_on_error_and_empty(self):
        failed = subprocess.CompletedProcess(
            ["git", "ls-files", "-z"],
            128,
            stdout=b"",
            stderr=b"fatal: not a git repository\n",
        )
        with mock.patch.object(check_public.subprocess, "run", return_value=failed):
            with self.assertRaises(RuntimeError):
                check_public.git_files()
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = check_public.main([])
            self.assertEqual(rc, 2)
            self.assertIn("git ls-files", err.getvalue())

        empty = subprocess.CompletedProcess(
            ["git", "ls-files", "-z"],
            0,
            stdout=b"",
            stderr=b"",
        )
        with mock.patch.object(check_public.subprocess, "run", return_value=empty):
            with self.assertRaises(RuntimeError):
                check_public.git_files()
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = check_public.main([])
            self.assertEqual(rc, 2)
            self.assertIn("no tracked files", err.getvalue())

        with mock.patch.object(check_public.subprocess, "run", side_effect=FileNotFoundError("git")):
            with self.assertRaises(RuntimeError):
                check_public.git_files()
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = check_public.main([])
            self.assertEqual(rc, 2)
            self.assertIn("git ls-files", err.getvalue())


if __name__ == "__main__":
    unittest.main()
