#!/usr/bin/env python3
"""Reject private data in this public repository.

Usage:
  python3 tools/check_public.py [path ...]     (default: every git-tracked file)

Fails on private IPv4 addresses (except the RFC 5737 documentation ranges, loopback and CIDR network
ranges), personal home paths, precise coordinates (3+ decimal places on a lat/lon line) and
credential-looking strings. Agent instruction files (CLAUDE.md,
AGENTS.md and similar) also fail on private infrastructure hostnames, when a list is configured (see
C4_PRIVATE_HOSTS below). Binary files are skipped. The exit status is 1 on any finding and 2 on
scanner/git error.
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
# Precise coordinates (3+ decimal places) on a line that names latitude or longitude.
# Word/identifier boundaries avoid matching ordinary words like "later", "plate", "long" or "clone".
LAT_LABEL = re.compile(
    r"(?<![A-Za-z])[Ll][Aa][Tt](?:[Ii][Tt][Uu][Dd][Ee])?(?![A-Za-z])"
    r"|(?<![A-Za-z])lat(?:itude)?(?=[A-Z])"
    r"|(?<=[a-z])Lat(?:itude)?(?![a-z])"
)
LON_LABEL = re.compile(
    r"(?<![A-Za-z])(?:[Ll][Oo][Nn](?:[Gg][Ii][Tt][Uu][Dd][Ee])?|[Ll][Nn][Gg]|[Ll][Aa][Tt][Ll][Oo][Nn])(?![A-Za-z])"
    r"|(?<![A-Za-z])(?:lon(?:gitude)?|lng)(?=[A-Z])"
    r"|(?<=[a-z])(?:Lon(?:gitude)?|Lng)(?![a-z])"
)
COORD_DECIMAL = re.compile(r"(?<![A-Za-z0-9_.])[+-]?\d{1,3}\.\d{3,}(?![A-Za-z0-9_.])")


def is_text(path, data):
    if path.lower().endswith(BINARY_SUFFIXES):
        return False
    return b"\x00" not in data[:8192]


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
        has_lat = bool(LAT_LABEL.search(line))
        has_lon = bool(LON_LABEL.search(line))
        if has_lat or has_lon:
            limit = 180.0 if has_lon else 90.0
            for m in COORD_DECIMAL.finditer(line):
                if abs(float(m.group(0))) <= limit:
                    # Never emit the coordinate value: CI logs are public.
                    yield lineno, "precise coordinate", ""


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
        detail = f": {text}" if text else ""
        print(f"FAIL {path}:{lineno} [S001] {kind}{detail}")
    print(f"{len(findings)} finding(s) in {len(paths)} file(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
