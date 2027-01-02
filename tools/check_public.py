#!/usr/bin/env python3
"""Reject private data in this public repository.

Usage:
  python3 tools/check_public.py [path ...]     (default: every git-tracked file)

Fails on private IPv4 addresses (except the RFC 5737 documentation ranges, loopback and CIDR network
ranges), personal home paths, precise coordinates (3+ real decimal places, trailing zeros not counted,
on a lat/lon line or inside a Latitude/Longitude XML property `<default>`) and
credential-looking strings. Agent instruction files (CLAUDE.md,
AGENTS.md and similar) also fail on private infrastructure hostnames, when a list is configured (see
C4_PRIVATE_HOSTS below). UTF-16 and UTF-32 text is decoded and scanned. Binary files are skipped by suffix; other
files with NUL bytes are also searched with those bytes removed. The exit status is 1 on any finding and 2 on
scanner/git error.

Device MAC addresses also fail, except placeholders (see _is_placeholder_mac). A lower-case or all-digit MAC
without separators only fails where the line names a MAC or appliance ID, or where it is a whole <default>
value.
"""
import argparse
import ipaddress
import os
import re
import subprocess
import sys
from urllib.parse import unquote

BINARY_SUFFIXES = (
    ".c4z", ".zip", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf", ".gz", ".tgz", ".pyc", ".woff",
    ".woff2", ".ttf", ".otf", ".mp3", ".mp4",
)
PRIVATE_IP = re.compile(
    r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|"
    r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"
)
CIDR_SUFFIX = re.compile(r"/(\d{1,2})(?![0-9A-Za-z_/-]|\.[0-9A-Za-z])")
DOC_IP_PREFIXES = ("192.0.2.", "198.51.100.", "203.0.113.", "127.", "0.0.0.0")
# The home path rules run on each line as written and, when that finds nothing, on a decoded copy (see
# _decoded_copies), so the patterns below do not spell out percent encoding or \uXXXX escapes.
UNICODE_ESCAPE = re.compile(r"\\+u([0-9A-Fa-f]{4})")
ESCAPED_SLASH = re.compile(r"\\+/")
# A user name. U+FFFD stands for a letter of a file that is not UTF-8, such as cp1252.
_NAME = r"([\w\ufffd][\w\ufffd.-]*)"
# Separators may be escaped any number of times (C:\\\\Users, C\:\\Users). The drive letter may also follow
# a \n, \r or \t escape inside a string literal. An admin share (\\host\c$\Users) is the same folder.
WINDOWS_HOME = re.compile(
    r"(?:(?:\b|(?<=\\[nrt]))[A-Za-z]\\*:|[\\/]+[A-Za-z]\$)[\\/]+Users[\\/]+" + _NAME,
    re.IGNORECASE,
)
# The same folder as Git Bash (/c/Users), WSL (/mnt/c/Users), Cygwin (/cygdrive/c/Users) and Docker Desktop
# (/host_mnt/c/Users, /run/desktop/mnt/host/c/Users) write it.
DRIVE_MOUNT_HOME = re.compile(
    r"(?:/mnt(?:/host)?|/cygdrive|/host_mnt|(?<![A-Za-z0-9_.)}~\\-])|(?<=\\[nrt]))/[A-Za-z]/Users/" + _NAME,
    re.IGNORECASE,
)
# A project folder named after its path, such as C--Users-<name>-repo. A dash ends the name.
DASHED_HOME = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]--Users-([\w\ufffd][\w\ufffd.]*)", re.IGNORECASE)
# /home matches under any parent (/var/home, /export/home, ~/home). Only /Users is anchored, so that a
# longer path such as ./Users/x or ${X}/Users/x is not mistaken for a macOS home.
UNIX_HOME = re.compile(
    r"(?:/home|(?:(?<![A-Za-z0-9_.)}~-])|(?<=\\[nrt]))/Users)/" + _NAME
)
ROOT_HOME = re.compile(
    r"(?:(?<![A-Za-z0-9_.)}~-])|(?<=\\[nrt]))/root(?:/[A-Za-z0-9._-]+|(?![A-Za-z0-9_.-]))"
)
# A MAC with one separator used throughout. A time range such as 12:05:35-12:05:50 mixes them, so it does
# not match. The lookarounds skip longer strings of pairs, such as certificate fingerprints.
MAC_SEPARATED = re.compile(
    r"(?<![0-9A-Za-z])(?<!\b[0-9A-Fa-f]{2}[:-])[0-9A-Fa-f]{2}([:-])(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}"
    r"(?![0-9A-Za-z]|[:-][0-9A-Fa-f]{2}\b)"
)
# A MAC without separators. Lower-case 12-digit hex is also how short commit hashes, image ids and row ids
# look, so it only counts on a line that names a MAC or an appliance ID, or as a whole <default> value (its
# property name is on another line). The last group of a UUID is skipped, except in versions 1 and 6, where it
# can be the host's MAC. The Bluetooth base UUID reads as version 1 but is a constant, so it is skipped too.
NOT_UUID_TAIL = (r"(?<![0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[02-57-9A-Fa-f][0-9A-Fa-f]{3}-[0-9A-Fa-f]{4}-)"
                 r"(?<!-0000-1000-8000-)")
MAC_BARE_UPPER = re.compile(NOT_UUID_TAIL + r"(?<![0-9A-Za-z])(?=[0-9]*[A-F])[0-9A-F]{12}(?![0-9A-Za-z])")
MAC_BARE_ANY = re.compile(NOT_UUID_TAIL + r"(?<![0-9A-Za-z])[0-9A-Fa-f]{12}(?![0-9A-Za-z])")
MAC_LABEL = re.compile(
    r"(?<![A-Za-z])(?:mac|Mac|MAC)(?:s|addr(?:ess)?(?:es)?)?(?![a-z]|OS)|[a-z]M(?:ac|AC)s?(?![a-z])"
    r"|(?i:app(?:liance)?[ _-]?id)|<default>\s*[0-9A-Fa-f]{12}\s*</default>"
)
ALLOWED_USERS = {"user", "users", "example", "runner", "public"}
# Agent instruction files must not name private infrastructure hosts.
AGENT_FILE = re.compile(
    r"(?:^|[\\/])(?:CLAUDE|AGENTS|GEMINI)\.md$|copilot-instructions\.md$|(?:^|[\\/])\.cursorrules$|"
    r"(?:^|[\\/])\.(?:cursor|claude|agents)[\\/]", re.IGNORECASE)
# The host names are private, so they are not listed here. They come from the C4_PRIVATE_HOSTS environment
# variable (comma separated) or from the untracked file tools/private_hosts.txt (one name per line).
# With neither set, the hostname rule does nothing.
PRIVATE_HOSTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "private_hosts.txt")


def load_private_hosts(environ=None, hosts_file=PRIVATE_HOSTS_FILE):
    """Return the private host names from the environment and the untracked file."""
    environ = os.environ if environ is None else environ
    names = [n for n in environ.get("C4_PRIVATE_HOSTS", "").split(",")]
    if hosts_file and os.path.isfile(hosts_file):
        with open(hosts_file, encoding="utf-8") as fh:
            names += fh.read().splitlines()
    return sorted({n.strip() for n in names if n.strip() and not n.strip().startswith("#")})


def infra_host_pattern(hosts):
    """Return a regex for whole-word matches of the given host names, or None for an empty list."""
    if not hosts:
        return None
    return re.compile(r"\b(?:" + "|".join(re.escape(h) for h in hosts) + r")\b", re.IGNORECASE)


TOKEN = re.compile(
    r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|pcp_board_[A-Za-z0-9]{20,}|"
    r"sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16})\b|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
# Precise coordinates (3+ real decimal places, trailing zeros not counted; see _is_precise) on a line that
# names latitude or longitude, or inside a
# Latitude/Longitude XML <property>'s <default>.
# Word/identifier boundaries avoid matching ordinary words like "later", "plate", "long" or "clone".
LAT_LABEL = re.compile(
    r"(?<![A-Za-z])[Ll][Aa][Tt](?:[Ii][Tt][Uu][Dd][Ee])?(?![A-Za-z])"
    r"|(?<![A-Za-z])[Ll]at(?:itude)?(?=[A-Z])"
    r"|(?<=[a-z])Lat(?:itude)?(?![a-z])"
)
LON_LABEL = re.compile(
    r"(?<![A-Za-z])(?:[Ll][Oo][Nn](?:[Gg][Ii][Tt][Uu][Dd][Ee])?|[Ll][Nn][Gg]|[Ll][Aa][Tt][Ll](?:[Oo][Nn]|[Nn][Gg]))(?![A-Za-z])"
    r"|(?<![A-Za-z])(?:[Ll]on(?:gitude)?|[Ll]ng)(?=[A-Z])"
    r"|(?<=[a-z])(?:Lon(?:gitude)?|Lng)(?![a-z])"
)
COORD_DECIMAL = re.compile(r"(?<![A-Za-z0-9_.])[+-]?\d{1,3}\.\d{3,}(?![A-Za-z0-9_]|\.\d)")
PROP_OPEN = re.compile(r"<property(?:\s[^>]*)?(?<!/)>", re.IGNORECASE)
PROP_CLOSE = re.compile(r"</property\s*>", re.IGNORECASE)
PROP_NAME = re.compile(r"<name>(.*?)</name>", re.IGNORECASE)
PROP_DEFAULT_INLINE = re.compile(r"<default>(.*?)</default>", re.IGNORECASE)
PROP_DEFAULT_OPEN = re.compile(r"<default(?:\s[^>]*)?(?<!/)>(.*)", re.IGNORECASE)
PROP_DEFAULT_CLOSE = re.compile(r"(.*?)</default\s*>", re.IGNORECASE)


def _wide_encoding(data):
    """Return the codec for UTF-16 or UTF-32 text, or None.

    UTF-32 needs a byte order mark. For UTF-16 with no byte order mark, mostly-ASCII UTF-16 is recognised by its NUL bytes: many on one side of each
    byte pair and almost none on the other.
    """
    # UTF-32 first: its little-endian mark begins with the UTF-16 one.
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return "utf-32"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    head = data[:8192]
    pairs = len(head) // 2
    even = head[0:pairs * 2:2].count(0)
    odd = head[1:pairs * 2:2].count(0)
    if odd > pairs * 0.4 and even <= pairs * 0.05:
        return "utf-16-le"
    if even > pairs * 0.4 and odd <= pairs * 0.05:
        return "utf-16-be"
    return None


def is_text(path, data):
    if path.lower().endswith(BINARY_SUFFIXES):
        return False
    return _wide_encoding(data) is not None or b"\x00" not in data[:8192]


def decode_text(data):
    """Decode the bytes of a file that is_text accepted."""
    return data.decode(_wide_encoding(data) or "utf-8", "replace")


def _is_placeholder_mac(value):
    """Return True for an address that is clearly made up.

    These are the RFC 7042 documentation range (00:00:5E:00:53:xx), one digit repeated, aa:bb:cc:dd:ee:xx,
    and any vendor prefix followed by 00:00:xx or 01:02:03.
    """
    digits = re.sub(r"[:-]", "", value).lower()
    return (digits.startswith(("00005e0053", "aabbccddee")) or len(set(digits)) == 1
            or digits[6:10] == "0000" or digits[6:] == "010203")


def _mac_matches(line):
    yield from MAC_SEPARATED.finditer(line)
    yield from (MAC_BARE_ANY if MAC_LABEL.search(line) else MAC_BARE_UPPER).finditer(line)


def _is_cidr_network(line, match):
    """Return True only for a private IPv4 CIDR network address, never a URL or host."""
    before = line[:match.start()]
    token_before = before.rsplit(None, 1)[-1] if before and not before[-1].isspace() else ""
    if "://" in token_before:
        return False
    suffix = CIDR_SUFFIX.match(line, match.end())
    if not suffix:
        return False
    try:
        net = ipaddress.IPv4Network(f"{match.group(0)}/{suffix.group(1)}", strict=True)
    except ValueError:
        return False
    return net.prefixlen < 32


def _is_precise(value):
    """Return True when the decimals hold 3 or more digits once trailing zeros are removed.

    Trailing zeros are padding, so 40.0000 is coarse. Only zeros after the last real digit are
    removed, so 12.3450 and 40.0010 are precise. A value with two real decimals, such as 40.120,
    is not precise, as 40.12 is not.
    """
    return len(value.split(".", 1)[1].rstrip("0")) >= 3


def _coord_matches(text, limit):
    for m in COORD_DECIMAL.finditer(text):
        if abs(float(m.group(0))) <= limit and _is_precise(m.group(0)):
            yield m


def _decoded_copies(line):
    """Yield the line with percent encoding (also repeated) decoded, then with \\uXXXX and \\/ decoded too.

    The first copy matters: after percent decoding, a separator followed by a name such as u and four hex
    digits reads as a \\uXXXX escape, and decoding it would remove the separator.
    """
    previous = None
    while line != previous:
        previous, line = line, unquote(line)
    yield line
    line = UNICODE_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), line)
    yield ESCAPED_SLASH.sub("/", line)


def _home_matches(line):
    """Yield (kind, matched text) for each personal home path in one line."""
    win_spans = []
    for m in WINDOWS_HOME.finditer(line):
        win_spans.append(m.span())
        if m.group(1).lower() not in ALLOWED_USERS:
            yield "personal Windows home path", m.group(0)
    for m in (*DRIVE_MOUNT_HOME.finditer(line), *DASHED_HOME.finditer(line)):
        if m.group(1).lower() not in ALLOWED_USERS:
            yield "personal Windows home path", m.group(0)
    for m in UNIX_HOME.finditer(line):
        if any(ws <= m.start() and m.end() <= we for ws, we in win_spans):
            continue
        if m.group(1).lower() not in ALLOWED_USERS:
            yield "personal home path", m.group(0)
    for m in ROOT_HOME.finditer(line):
        # Skip XML/HTML closing tags like </root>.
        if (
            m.group(0) == "/" + "root"
            and m.start() > 0
            and line[m.start() - 1] == "<"
            and line[m.end():m.end() + 1] == ">"
        ):
            continue
        yield "personal home path", m.group(0)


def scan_text(text, agent_file=False, infra_host=None):
    """Yield (line number, kind, matched text) for private data in one file's text."""
    in_prop = False
    prop_limit = None
    in_default = False
    for lineno, line in enumerate(text.splitlines(), 1):
        if agent_file and infra_host:
            for m in infra_host.finditer(line):
                yield lineno, "infrastructure hostname in an agent file", m.group(0)
        for m in PRIVATE_IP.finditer(line):
            ip = m.group(0)
            if ip.startswith(DOC_IP_PREFIXES):
                continue
            if _is_cidr_network(line, m):
                continue
            yield lineno, "private IPv4 address", ip
        for m in _mac_matches(line):
            if not _is_placeholder_mac(m.group(0)):
                # Only the vendor part is printed: CI logs are public.
                yield lineno, "device MAC address", m.group(0)[:6] + "..."
        homes = list(_home_matches(line))
        for plain in _decoded_copies(line):
            if homes:
                break
            homes = list(_home_matches(plain))
        for kind, found in homes:
            # ASCII only, so that printing a finding cannot fail on a narrow console.
            yield lineno, kind, found.encode("ascii", "backslashreplace").decode()
        for m in TOKEN.finditer(line):
            yield lineno, "credential-like token", m.group(0)[:8] + "..."
        has_lat = bool(LAT_LABEL.search(line))
        has_lon = bool(LON_LABEL.search(line))
        reported_coord = False
        if has_lat or has_lon:
            limit = 180.0 if has_lon else 90.0
            for _ in _coord_matches(line, limit):
                # Never emit the coordinate value: CI logs are public.
                yield lineno, "precise coordinate", ""
                reported_coord = True
        if PROP_OPEN.search(line):
            # Reset on every <property> so an unclosed block cannot leak its label.
            in_prop = True
            prop_limit = None
            in_default = False
        if in_prop:
            name_m = PROP_NAME.search(line)
            if name_m:
                prop_name = name_m.group(1)
                if LON_LABEL.search(prop_name):
                    prop_limit = 180.0
                elif LAT_LABEL.search(prop_name):
                    prop_limit = 90.0
                else:
                    prop_limit = None
            if prop_limit is not None:
                default_inline = PROP_DEFAULT_INLINE.search(line)
                if default_inline:
                    if not reported_coord:
                        for _ in _coord_matches(default_inline.group(1), prop_limit):
                            yield lineno, "precise coordinate", ""
                    in_default = False
                elif in_default:
                    default_close = PROP_DEFAULT_CLOSE.search(line)
                    fragment = default_close.group(1) if default_close else line
                    if not reported_coord:
                        for _ in _coord_matches(fragment, prop_limit):
                            yield lineno, "precise coordinate", ""
                    if default_close:
                        in_default = False
                else:
                    default_open = PROP_DEFAULT_OPEN.search(line)
                    if default_open:
                        in_default = True
                        if not reported_coord:
                            for _ in _coord_matches(default_open.group(1), prop_limit):
                                yield lineno, "precise coordinate", ""
            elif PROP_DEFAULT_CLOSE.search(line):
                in_default = False
        if PROP_CLOSE.search(line):
            in_prop = False
            prop_limit = None
            in_default = False


def git_files():
    try:
        r = subprocess.run(["git", "ls-files", "-z"], capture_output=True)
    except OSError as exc:
        raise RuntimeError(f"git ls-files failed: {exc}") from exc
    if r.returncode != 0:
        detail = r.stderr.decode("utf-8", "replace").strip()
        msg = f"git ls-files failed (exit {r.returncode})"
        if detail:
            msg += f": {detail}"
        raise RuntimeError(msg)
    files = [f for f in r.stdout.decode("utf-8", "replace").split("\0") if f]
    if not files:
        raise RuntimeError("git ls-files returned no tracked files")
    return files


def scan_data(path, data, agent_file=False, infra_host=None):
    """Return the (line number, kind, matched text) findings for one file's bytes.

    A file with NUL bytes is also searched with them removed. That finds ASCII in UTF-16 or UTF-32 that is
    not detected, such as a UTF-16 block appended to a UTF-8 file, and UTF-8 text in a file read as UTF-16.
    """
    if path.lower().endswith(BINARY_SUFFIXES):
        return []
    findings = []
    if is_text(path, data):
        findings = list(scan_text(decode_text(data), agent_file, infra_host))
    if b"\x00" in data:
        seen = {(kind, text) for _, kind, text in findings}
        stripped = data.replace(b"\x00", b"").decode("utf-8", "replace")
        findings += [f for f in scan_text(stripped, agent_file, infra_host) if (f[1], f[2]) not in seen]
    return findings


def scan_paths(paths, infra_host=None):
    findings = []
    for path in paths:
        if not os.path.isfile(path):
            continue
        with open(path, "rb") as fh:
            data = fh.read()
        for lineno, kind, text in scan_data(path, data, bool(AGENT_FILE.search(path)), infra_host):
            findings.append((path, lineno, kind, text))
    return findings


def main(argv=None):
    ap = argparse.ArgumentParser(description="Reject private data in this public repository.")
    ap.add_argument("paths", nargs="*", help="files to scan (default: every git-tracked file)")
    args = ap.parse_args(argv)
    if args.paths:
        paths = args.paths
    else:
        try:
            paths = git_files()
        except RuntimeError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
    findings = scan_paths(paths, infra_host_pattern(load_private_hosts()))
    for path, lineno, kind, text in findings:
        detail = f": {text}" if text else ""
        print(f"FAIL {path}:{lineno} [S001] {kind}{detail}")
    print(f"{len(findings)} finding(s) in {len(paths)} file(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
