#!/usr/bin/env python3
"""Reject private data in this public repository.

Usage:
  python3 tools/check_public.py [path ...]     (default: every git-tracked file)

Fails on private IPv4 addresses (except the RFC 5737 documentation ranges, loopback and CIDR network
ranges), personal home paths and credential-looking strings. Agent instruction files (CLAUDE.md,
AGENTS.md and similar) also fail on private infrastructure hostnames, when a list is configured (see
C4_PRIVATE_HOSTS below). Binary files are skipped. The exit status is 1 on any finding and 2 on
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
WINDOWS_HOME = re.compile(
    r"\b[A-Za-z]:(?:\\{1,2}|/)Users(?:\\{1,2}|/)([A-Za-z0-9_][A-Za-z0-9._-]*)",
    re.IGNORECASE,
)
# /home matches under any parent (/var/home, /export/home, ~/home). Only /Users is anchored, so that a
# longer path such as ./Users/x or ${X}/Users/x is not mistaken for a macOS home.
UNIX_HOME = re.compile(
    r"(?:/home|(?<![A-Za-z0-9_.)}~-])/Users)/([A-Za-z0-9_][A-Za-z0-9._-]*)"
)
ROOT_HOME = re.compile(r"(?<![A-Za-z0-9_.)}~-])/root(?:/[A-Za-z0-9._-]+|(?![A-Za-z0-9_.-]))")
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


def is_text(path, data):
    if path.lower().endswith(BINARY_SUFFIXES):
        return False
    return b"\x00" not in data[:8192]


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


def scan_text(text, agent_file=False, infra_host=None):
    """Yield (line number, kind, matched text) for private data in one file's text."""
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
        win_spans = []
        for m in WINDOWS_HOME.finditer(line):
            win_spans.append(m.span())
            if m.group(1).lower() not in ALLOWED_USERS:
                yield lineno, "personal Windows home path", m.group(0)
        for m in UNIX_HOME.finditer(line):
            if any(ws <= m.start() and m.end() <= we for ws, we in win_spans):
                continue
            if m.group(1).lower() not in ALLOWED_USERS:
                yield lineno, "personal home path", m.group(0)
        for m in ROOT_HOME.finditer(line):
            # Skip XML/HTML closing tags like </root>.
            if (
                m.group(0) == "/" + "root"
                and m.start() > 0
                and line[m.start() - 1] == "<"
                and line[m.end():m.end() + 1] == ">"
            ):
                continue
            yield lineno, "personal home path", m.group(0)
        for m in TOKEN.finditer(line):
            yield lineno, "credential-like token", m.group(0)[:8] + "..."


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


def scan_paths(paths, infra_host=None):
    findings = []
    for path in paths:
        if not os.path.isfile(path):
            continue
        with open(path, "rb") as fh:
            data = fh.read()
        if not is_text(path, data):
            continue
        for lineno, kind, text in scan_text(
                data.decode("utf-8", "replace"), bool(AGENT_FILE.search(path)), infra_host):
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
        print(f"FAIL {path}:{lineno} [S001] {kind}: {text}")
    print(f"{len(findings)} finding(s) in {len(paths)} file(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
