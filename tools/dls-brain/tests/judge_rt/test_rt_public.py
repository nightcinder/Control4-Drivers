"""RT-P: the step-5 files hold no LAN addresses, home paths or tokens (public repo, plan section 0).

Scans, with tools/check_public.py's own rules plus a stricter IPv4 rule, every
text file the builder and the judge own in step 5, whether or not git tracks
it yet. Also checks that the shipped house.yaml keeps placeholder sensor hosts.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import re

import pytest
import yaml

from rt_support import BRAIN_ROOT, HOUSE_YAML, PRESENCE_DIR, TOOLS

IPV4 = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")
ALLOWED_IP_PREFIXES = ("127.", "0.0.0.0", "192.0.2.", "198.51.100.", "203.0.113.")
SUFFIXES = {".py", ".md", ".txt", ".yaml", ".yml", ".json", ".toml", ".cfg", ".ini", ".service", ""}
NAMES = {"Dockerfile", "requirements.txt", "dls-presence-run"}


def _check_public():
    spec = importlib.util.spec_from_file_location("check_public_rt", TOOLS / "check_public.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def step5_files() -> list[Path]:
    roots = [BRAIN_ROOT / "dls2rt", BRAIN_ROOT / "tests" / "rt", BRAIN_ROOT / "tests" / "judge_rt",
             BRAIN_ROOT / "shadow", PRESENCE_DIR]
    out = [BRAIN_ROOT / "STEP5-REPORT.md", BRAIN_ROOT / "STEP5-PLAN.md"]
    for r in roots:
        if r.is_dir():
            out += [p for p in r.rglob("*") if p.is_file() and "__pycache__" not in p.parts
                    and (p.suffix in SUFFIXES or p.name in NAMES)]
    return [p for p in out if p.is_file()]


def test_rt_public_no_private_data_in_step5_files():
    cp = _check_public()
    findings = []
    for p in step5_files():
        text = p.read_text(encoding="utf-8", errors="replace")
        for lineno, kind, hit in cp.scan_text(text):
            findings.append(f"{p.relative_to(TOOLS)}:{lineno}: {kind} {hit}")
    assert not findings, "\n".join(findings[:20])


def test_rt_public_no_hard_coded_addresses_in_runtime_code():
    files = [p for p in step5_files() if p.suffix == ".py" and "judge_rt" not in p.parts]
    if not (BRAIN_ROOT / "dls2rt").is_dir():
        pytest.fail("tools/dls-brain/dls2rt does not exist yet (builder)", pytrace=False)
    bad = []
    for p in files:
        for lineno, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            for m in IPV4.finditer(line):
                ip = m.group(0)
                if all(0 <= int(x) <= 255 for x in m.groups()) and not ip.startswith(ALLOWED_IP_PREFIXES):
                    bad.append(f"{p.relative_to(TOOLS)}:{lineno}: {ip}")
    assert not bad, "\n".join(bad[:20])


def test_rt_public_house_yaml_hosts_are_placeholders():
    raw = yaml.safe_load(HOUSE_YAML.read_text(encoding="utf-8"))
    for sid, s in (raw.get("sensors") or {}).items():
        host = str(s.get("host", ""))
        assert host.startswith("<") and host.endswith(">"), f"sensor {sid} host is not a placeholder"
    loc = raw.get("location") or {}
    for key in ("lat", "lon", "tz"):
        val = str(loc.get(key, ""))
        assert val.startswith("<") and val.endswith(">"), f"location.{key} is not a placeholder"
