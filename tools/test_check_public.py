"""Regression tests for tools/check_public.py.

Run: python3 -m unittest -v tools/test_check_public.py
"""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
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

    def test_git_bash_and_wsl_windows_home_fails(self):
        for sample in ("/c/Users" + "/alice/x", "/mnt/c/Users" + "/alice/x", "cd /d/users" + "/alice",
                       "file:///c/Users" + "/alice/x", 'P="/mnt/c/Users' + '/alice"'):
            with self.subTest(sample=sample):
                self.assertEqual(kinds(sample), ["personal Windows home path"])

    def test_escaped_windows_home_fails(self):
        cases = (
            r"C:\\Users" + r"\\alice\\x",
            r"C:\\\\Users" + r"\\\\alice",
            r"C:\/Users" + r"\/alice\/x",
            r"C\:\\Users" + r"\\alice",
            r'"line\nC:\\Users' + r'\\alice"',
            r'"a\tC:\Users' + r'\alice"',
        )
        for sample in cases:
            with self.subTest(sample=sample):
                self.assertEqual(kinds(sample), ["personal Windows home path"])

    def test_other_spellings_of_windows_home_fail(self):
        cases = (
            r"\/c\/Users" + r"\/alice",
            r"\/mnt\/c\/Users" + r"\/alice",
            r'"x\n/c/Users' + '/alice"',
            r'"x\t/mnt/c/Users' + '/alice"',
            "file:///c%3A/Users" + "/alice/x",
            "C%3A%5CUsers" + "%5Calice%5Cx",
            "file%3A%2F%2F%2Fc%3A%2FUsers" + "%2Falice",
            "/cygdrive/c/Users" + "/alice",
            "/host_mnt/c/Users" + "/alice",
            "/run/desktop/mnt/host/c/Users" + "/alice",
            r"\\host\c$\Users" + r"\alice",
            "//host/c$/Users" + "/alice",
            "projects/C--Users" + "-alice-repo",
        )
        for sample in cases:
            with self.subTest(sample=sample):
                self.assertEqual(kinds(sample), ["personal Windows home path"])

    def test_unix_home_after_a_string_escape_fails(self):
        for sample in (r'"x\n/Users' + '/alice"', r'"x\n/' + 'root"'):
            with self.subTest(sample=sample):
                self.assertEqual(kinds(sample), ["personal home path"])

    def test_other_spellings_with_placeholders_pass(self):
        for sample in (r".\/a\/Users\/list", r"\/c\/Users\/Public", "file:///c%3A/Users/Public/x",
                       "C%3A%5CUsers%5C%3Cuser%3E", "/cygdrive/c/Users/<user>", r"\\host\c$\Users\Public",
                       "C--Users-user-repo"):
            with self.subTest(sample=sample):
                self.assertEqual(kinds(sample), [])

    def test_drive_and_escaped_placeholders_pass(self):
        for sample in ("/c/Users/<user>/x", "/mnt/c/Users/Public/x", "/c/Users/$USER",
                       r"C:\\\\Users\\\\<user>", r"C:\/Users\/Public", "./a/Users/list"):
            with self.subTest(sample=sample):
                self.assertEqual(kinds(sample), [])

    def test_utf16_text_is_scanned(self):
        # Fake path, split so this test file does not itself trip the repo scan.
        text = "first line\r\npath C:\\Users" + "\\alice\\x\r\n"
        cases = {
            "utf-16 with BOM": text.encode("utf-16"),
            "big endian with BOM": b"\xfe\xff" + text.encode("utf-16-be"),
            "little endian without BOM": text.encode("utf-16-le"),
            "big endian without BOM": text.encode("utf-16-be"),
            "utf-32 with BOM": text.encode("utf-32"),
            "utf-32 big endian with BOM": b"\x00\x00\xfe\xff" + text.encode("utf-32-be"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "notes.txt")
            for label, data in cases.items():
                with self.subTest(label=label):
                    with open(path, "wb") as fh:
                        fh.write(data)
                    self.assertEqual(
                        [(line, kind) for _, line, kind, _ in check_public.scan_paths([path])],
                        [(2, "personal Windows home path")],
                    )

    def test_undetected_wide_text_is_still_searched(self):
        path_line = "C:\\Users" + "\\alice\\x\r\n"
        cases = {
            "utf-16 appended early": b"plain text\n" * 100 + path_line.encode("utf-16-le"),
            "utf-16 appended late": b"plain text\n" * 1000 + path_line.encode("utf-16-le"),
            "utf-8 appended to utf-16": "first\n".encode("utf-16") + path_line.encode("utf-8"),
            "mostly non-ASCII utf-16, no BOM": ("\u65e5\u672c" * 200 + "\n" + path_line).encode("utf-16-le"),
            "utf-32, no BOM": path_line.encode("utf-32-le"),
        }
        for label, data in cases.items():
            with self.subTest(label=label):
                self.assertEqual(
                    [kind for _, kind, _ in check_public.scan_data("notes.txt", data)],
                    ["personal Windows home path"],
                )

    def test_binary_file_without_private_data_passes(self):
        data = b"\x7fELF\x00\x00" + bytes(range(256)) * 20
        self.assertEqual(check_public.scan_data("blob.bin", data), [])
        self.assertEqual(check_public.scan_data("pkg.c4z", b"\x00/home/" + b"alice"), [])

    def test_percent_encoded_mount_and_non_ascii_name_fail(self):
        for sample in ("u=%2Fc%2FUsers" + "%2Falice", "%2Fmnt%2Fc%2FUsers" + "%2Falice",
                       "C:\\Users" + "\\\u00e9lodie\\x", "/c/Users" + "/\u00e9lodie"):
            with self.subTest(sample=sample):
                self.assertEqual(kinds(sample), ["personal Windows home path"])

    def test_encoded_home_paths_fail(self):
        cases = (
            ("file%3A%2F%2F%2Fc%2FUsers" + "%2Falice", "personal Windows home path"),
            ("q=%22%2Fc%2FUsers" + "%2Falice", "personal Windows home path"),
            ("%252Fc%252FUsers" + "%252Falice", "personal Windows home path"),
            ("c%3A/Users" + "/%C3%A9lodie", "personal Windows home path"),
            ("/c/Users" + r"/\u00e9lodie", "personal Windows home path"),
            ("%2Fhome" + "%2Falice", "personal home path"),
            ("%2FUsers" + "%2Falice", "personal home path"),
            (r"\/home" + r"\/alice", "personal home path"),
            (r"\/Users" + r"\/alice", "personal home path"),
            ("/home" + "/%C3%A9lodie", "personal home path"),
            ("/home" + r"/\u00e9lodie", "personal home path"),
            ("/home" + "/user%C3%A9", "personal home path"),
            ("C%3A%5CUsers" + "%5Cubeda", "personal Windows home path"),
        )
        for sample, kind in cases:
            with self.subTest(sample=sample):
                self.assertEqual(kinds(sample), [kind])

    def test_encoded_placeholders_pass(self):
        for sample in ("%2Fhome%2Fuser", r"\/Users\/Public", "c%3A/Users/%3Cuser%3E", "/home/%24USER"):
            with self.subTest(sample=sample):
                self.assertEqual(kinds(sample), [])

    def test_non_utf8_name_fails_and_prints_as_ascii(self):
        found = check_public.scan_data("notes.txt", ("/home" + "/\u00e9lodie\n").encode("cp1252"))
        self.assertEqual([kind for _, kind, _ in found], ["personal home path"])
        self.assertTrue(found[0][2].isascii())

    def test_all_rules_run_on_text_with_nul_bytes(self):
        ip = "192.168." + "1.20"
        cases = {
            "utf-8 then utf-16": ("host " + ip + "\n").encode() + ("pad line\n" * 20).encode("utf-16-le"),
            "utf-16 appended to utf-8": b"plain text\n" * 100 + ("host " + ip).encode("utf-16-le"),
        }
        for label, data in cases.items():
            with self.subTest(label=label):
                self.assertEqual(
                    [kind for _, kind, _ in check_public.scan_data("notes.txt", data)],
                    ["private IPv4 address"],
                )

    def test_hostname_rule_runs_on_text_with_nul_bytes(self):
        data = b"plain text\n" * 100 + "deploy on hostone".encode("utf-16-le")
        found = check_public.scan_data("AGENTS.md", data, True, infra_host_pattern(["hostone"]))
        self.assertEqual([kind for _, kind, _ in found], ["infrastructure hostname in an agent file"])

    def test_binary_data_is_still_skipped(self):
        for data in (b"\x00" * 64, b"\x7fELF\x02\x01\x01" + b"\x00" * 32 + bytes(range(256))):
            with self.subTest(data=data[:8]):
                self.assertFalse(check_public.is_text("blob.bin", data))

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

    def test_precise_coordinates_fail_without_value(self):
        # Split literals so this test file does not itself trip the repo scan.
        lat_val = "40." + "12345"
        lon_val = "-75." + "67890"
        cases = (
            'local LAT = "' + lat_val + '"',
            'local LON = "' + lon_val + '"',
            '["Latitude"] = "' + lat_val + '"',
            '["Longitude"] = "' + lon_val + '"',
            "lat = " + lat_val,
            "lon: " + lon_val,
            "lng: " + lon_val,
            "HOME_LAT=" + lat_val,
            "homeLon = " + lon_val,
            "latlng = '" + lat_val + ", " + lon_val + "'",
            "LatLng = '" + lat_val + "'",
            "LatitudeDeg = " + lat_val,
            "LonDeg = " + lon_val,
            "LatDeg = " + lat_val,
            "LngDeg = " + lon_val,
            "Latitude is " + lat_val + ".",
            "Longitude is " + lon_val + ". Next sentence.",
            "latitude=" + lat_val + "&longitude=" + lon_val,
            "lat = -0." + "123",
            "lon = -122." + "4194",
        )
        for sample in cases:
            with self.subTest(sample=sample):
                results = list(scan_text(sample))
                self.assertTrue(results)
                for _, kind, text in results:
                    self.assertEqual(kind, "precise coordinate")
                    self.assertEqual(text, "")
                    self.assertNotIn(lat_val, text)
                    self.assertNotIn(lon_val, text)

    def test_precise_coordinate_cli_omits_value(self):
        lat_val = "40." + "123456"
        with tempfile.NamedTemporaryFile("w", suffix=".lua", delete=False, encoding="utf-8") as fh:
            fh.write('local LAT = "' + lat_val + '"\n')
            tmp_path = fh.name
        try:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = check_public.main([tmp_path])
            self.assertEqual(rc, 1)
            output = out.getvalue()
            self.assertIn(f"{tmp_path}:1", output)
            self.assertIn("precise coordinate", output)
            self.assertNotIn(lat_val, output)
        finally:
            os.unlink(tmp_path)

    def test_coarse_coordinates_and_non_coordinates_pass(self):
        cases = (
            'local LAT = "40"',
            'local LAT = "40.0"',
            'local LAT = "40.8"',
            'local LAT = "40.12"',
            'local LON = "-75.0"',
            'local LON = "-75.12"',
            "local L = (280.460 + 0.9856474 * n) % 360",
            "local gmst = (18.697374558 + 24.06570982441908 * n) % 24",
            "local SUN_HORIZON = -0.833",
            "local eps = rad(23.439 - 0.0000004 * n)",
            "local later = 40.12345",
            "local standalone = -75.12345",
            "local plate = 12.3456",
            "local Latest = 40.12345",
            "local Longer = -75.12345",
            "local OnDriverLateInit = 40.12345",
            "local lat = 91.234",
            "local lon = -181.234",
            "local Latitude = 1.17.123",
        )
        for sample in cases:
            with self.subTest(sample=sample):
                self.assertEqual(kinds(sample), [])

    def test_zero_padded_coarse_coordinates_pass(self):
        # Trailing zeros are padding: a coarse value written with four decimals is not precise.
        cases = (
            'local LAT = "40.' + '0000"',
            'local LON = "-75.' + '0000"',
            "lat = 40." + "0000",
            "lon: -75." + "0000",
            "latlng = '40." + "0000, -75.0000'",
            "Latitude is 40." + "0000.",
            "lat = 40." + "120",
        )
        for sample in cases:
            with self.subTest(sample=sample):
                self.assertEqual(kinds(sample), [])
        xml = (
            "<property>\n"
            "  <name>Latitude</name>\n"
            "  <default>40." + "0000</default>\n"
            "</property>\n"
            "<property>\n"
            "  <name>Longitude</name>\n"
            "  <default>\n"
            "    -75." + "0000\n"
            "  </default>\n"
            "</property>\n"
        )
        self.assertEqual(list(scan_text(xml)), [])

    def test_precise_coordinates_with_trailing_or_middle_zeros_fail_without_value(self):
        # A precise value stays a finding when zeros follow its last real digit or sit in the middle.
        cases = (
            ("lat = " + "12." + "3450", "precise coordinate"),
            ("lon = -" + "75." + "67890", "precise coordinate"),
            ("lat = " + "40." + "0010", "precise coordinate"),
            ('local LAT = "' + "12." + '3450"', "precise coordinate"),
        )
        for sample, expected in cases:
            with self.subTest(sample=sample):
                results = list(scan_text(sample))
                self.assertEqual(len(results), 1)
                _, kind, text = results[0]
                self.assertEqual(kind, expected)
                self.assertEqual(text, "")
        xml = (
            "<property>\n"
            "  <name>Latitude</name>\n"
            "  <default>" + "12." + "3450</default>\n"
            "</property>\n"
            "<property>\n"
            "  <name>Longitude</name>\n"
            "  <default>-" + "75." + "67890</default>\n"
            "</property>\n"
        )
        self.assertEqual(list(scan_text(xml)), [(3, "precise coordinate", ""), (7, "precise coordinate", "")])

    def test_multiline_xml_property_coordinates_fail_without_value(self):
        lat_val = "40." + "12345"
        lon_val = "-122." + "4194"
        for prop_name, val, expected_line in (
            ("Latitude", lat_val, 4),
            ("Longitude", lon_val, 4),
        ):
            xml = (
                "<property>\n"
                f"  <name>{prop_name}</name>\n"
                "  <type>STRING</type>\n"
                f"  <default>{val}</default>\n"
                "</property>\n"
            )
            with self.subTest(prop_name=prop_name):
                results = list(scan_text(xml))
                self.assertEqual(results, [(expected_line, "precise coordinate", "")])

    def test_multiline_xml_default_block_fails_without_value(self):
        lat_val = "40." + "12345"
        xml = (
            "<property>\n"
            "  <name>Latitude</name>\n"
            "  <type>STRING</type>\n"
            "  <default>\n"
            f"    {lat_val}\n"
            "  </default>\n"
            "</property>\n"
        )
        self.assertEqual(list(scan_text(xml)), [(5, "precise coordinate", "")])

    def test_multiline_xml_property_bounds_and_isolation(self):
        val = "40." + "12345"
        lon_only = "122." + "4194"
        after_close = (
            "<property>\n"
            "  <name>Latitude</name>\n"
            "  <type>STRING</type>\n"
            "  <default></default>\n"
            "</property>\n"
            f"<default>{val}</default>\n"
        )
        other_prop = (
            "<property>\n"
            "  <name>Latitude</name>\n"
            "  <default></default>\n"
            "</property>\n"
            "<property>\n"
            "  <name>Threshold</name>\n"
            f"  <default>{val}</default>\n"
            "</property>\n"
        )
        unclosed_prop = (
            "<property>\n"
            "  <name>Latitude</name>\n"
            "  <type>STRING</type>\n"
            "<property>\n"
            "  <name>Threshold</name>\n"
            f"  <default>{val}</default>\n"
            "</property>\n"
        )
        unclosed_unnamed = (
            "<property>\n"
            "  <name>Latitude</name>\n"
            "<property>\n"
            f"  <default>{val}</default>\n"
            "</property>\n"
        )
        lat_out_of_range = (
            "<property>\n"
            "  <name>Latitude</name>\n"
            f"  <default>{lon_only}</default>\n"
            "</property>\n"
        )
        for label, xml in (
            ("after_close", after_close),
            ("other_prop", other_prop),
            ("unclosed_prop", unclosed_prop),
            ("unclosed_unnamed", unclosed_unnamed),
            ("lat_out_of_range", lat_out_of_range),
        ):
            with self.subTest(label=label):
                self.assertEqual(list(scan_text(xml)), [])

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
