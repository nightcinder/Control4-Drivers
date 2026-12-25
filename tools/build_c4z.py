#!/usr/bin/env python3
"""Package each driver folder under drivers/ into c4z/<package>.c4z (a .c4z is a zip).

Each driver folder holds <Name>_driver.xml + <Name>_driver.lua (stable names) plus optional www/ (icons, docs).
The XML's <script file="..."> says what Composer expects the Lua file to be called inside the package; this script
renames on the way in, so the repo filenames never have to change.

Before a driver is built, its pre-flight checks run (tools/check_c4z.py). If any fail, that driver is not built.
If the driver's source differs from the existing c4z/<name>.c4z (ignoring <version> and <modified>), <version> is
bumped to max(XML version, version at git HEAD, version in the c4z) + 1 and <modified> is set to the local time,
in the same format the file already uses. Unchanged source is not bumped.
For integer-versioned drivers, the bump also syncs the Lua version constant and Driver Version default.
The documentation sync covers only the "Driver version N" header in www/documentation.html. Semver labels stay hand-managed.

Moen Smart Shower also needs a few files from Control4's public Lua library, drivers-common-public. They are not
stored in this repo (see README). Point C4_COMMON_PUBLIC at a clone of that library and they are copied in:

    git clone https://github.com/snap-one/drivers-common-public ~/drivers-common-public
    C4_COMMON_PUBLIC=~/drivers-common-public python3 tools/build_c4z.py

Usage:  python3 tools/build_c4z.py [--dry-run] [driver-folder ...]   (no arguments = build everything)
--dry-run runs the bump plan and all checks and reports what would be bumped and built, writing nothing.
After preflight, c4sim checks the planned driver and runs the full test suite. C4SIM_SKIP=1 bypasses c4sim.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime

from check_c4z import (
    DRIVER_CONST_RE, check_folder, head_layout, has_driver_files, layout, load_source, package_layout, script_name,
    sig, xml_facts,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DRIVERS = os.path.join(ROOT, "drivers")
DIST = os.path.join(ROOT, "c4z")
COMMON = os.environ.get("C4_COMMON_PUBLIC")
COMMON_FILES = [
    "global/handlers.lua", "global/lib.lua", "global/timer.lua", "global/url.lua",
    "module/json.lua", "module/metrics.lua", "module/websocket.lua",
]
# Some drivers were first installed in Composer under a different .c4z name than their folder. Composer matches an
# update to the installed driver by package name (and the XML icon paths use it), so build those under the original name.
PACKAGE_NAMES = {
    "dls-actuator": "dls-actuator",
    "haiku-senseme-fan": "Haiku_SenseME_Fan",
    "haiku-senseme-light": "Haiku_SenseME_Light",
    "intellifire": "IntelliFire_driver",
    "lifx-lan": "lifx_lan",
    "moen-smart-shower": "Moen_Smart_Shower_Standalone_driver_v200",
    "yale-assure-lock-2": "Yale_AssureLock2",
    "daylight-lighting-scheduler": "daylight_lighting_scheduler",
    "media-remote-bridge-untested": "MediaRemoteBridge",
    "unifi-controller": "UniFi_PDU_Controls",
    "unifi-outlet": "UniFi_Outlet",
}
REQUIRE_COMMON = re.compile(r"^\s*(?:\w+\s*=\s*)?require\s*\(?\s*['\"]drivers-common-public", re.M)
PROPERTY_RE = re.compile(r"<property(?:\s[^>]*)?>.*?</property\s*>", re.S)
VERSION_NAME_RE = re.compile(r"<name>\s*Driver Version\s*</name>")
DEFAULT_RE = re.compile(r"<default\s*(?:/>|>.*?</default\s*>)|(?=</property\s*>)", re.S)
DOC_VERSION_RE = re.compile(
    rb"<!--.*?-->|<table\b[^>]*>.*?</table\s*>|"
    rb"<(?:h[1-6]|p|header|div)\b[^>]*>\s*Driver\s+version\s+(\d+)\b(?!\.\d)", re.I | re.S,
)
DOC_PATH = "www/documentation.html"


def format_modified(existing, now):
    """Format <modified> the way the file already does (zero-padded or not hour), e.g. 11/12/2026 08:30 PM."""
    m = re.match(r"\d{2}/\d{2}/\d{4} (\d{1,2}):", existing or "")
    pad = not m or len(m.group(1)) == 2
    hour = now.hour % 12 or 12
    hs = f"{hour:02d}" if pad else str(hour)
    return f"{now:%m/%d/%Y} {hs}:{now:%M} {'AM' if now.hour < 12 else 'PM'}"


def set_tag(text, tag, value):
    new, n = re.subn(rf"<{tag}>[^<]*</{tag}>", f"<{tag}>{value}</{tag}>", text, count=1)
    if n == 0 and tag == "modified":
        new, n = re.subn(r"(</version>)", rf"\1\n\t<modified>{value}</modified>", text, count=1)
    if n == 0:
        raise ValueError(f"no <{tag}> element to update")
    return new


def sync_version_default(xml, version):
    for match in PROPERTY_RE.finditer(xml):
        prop = match[0]
        if VERSION_NAME_RE.search(prop):
            updated = DEFAULT_RE.sub(f"<default>{version}</default>", prop, count=1)
            return xml[:match.start()] + updated + xml[match.end():]
    return xml


def plan_bump(path):
    """Return ((updated files, summary), None) when source differs from the existing c4z, else (None, reason)."""
    names, files = load_source(path)
    xml_rel, lua_rel = names
    name = os.path.basename(os.path.normpath(path))
    cur_xml = files[xml_rel]
    pkg_file = os.path.join(DIST, PACKAGE_NAMES.get(name, name) + ".c4z")
    if not os.path.isfile(pkg_file):
        return None, "no existing c4z to compare against"
    pkg_lay = package_layout(pkg_file)
    if pkg_lay is None:
        raise ValueError(f"c4z/{os.path.basename(pkg_file)} is not a readable package")
    if sig(layout(files, xml_rel, lua_rel)) == sig(pkg_lay):
        return None, f"source unchanged since c4z/{os.path.basename(pkg_file)}"
    _, cur_v, old_mod = xml_facts(cur_xml)
    if cur_v is None:
        raise ValueError("<version> is not an integer, so it cannot be bumped")
    _, pkg_v, _ = xml_facts(pkg_lay["driver.xml"])
    head = head_layout(path)
    head_v = xml_facts(head["driver.xml"])[1] if head else None
    new_v = max(v for v in (cur_v, head_v, pkg_v) if v is not None) + 1
    new_mod = format_modified(old_mod, datetime.now())
    text = cur_xml.decode("utf-8")
    text = set_tag(text, "version", new_v)
    text = set_tag(text, "modified", new_mod)
    changes = {}
    summary = [f"<version> {cur_v} -> {new_v}", f"<modified> {new_mod}"]

    lua = files[lua_rel].decode("utf-8", "surrogateescape")
    const = DRIVER_CONST_RE.search(lua)
    version = str(new_v)
    if const and const[1].isdecimal():
        if const[1] != version:
            lua = lua[:const.start(1)] + version + lua[const.end(1):]
            changes[lua_rel] = lua.encode("utf-8", "surrogateescape")
            summary.append(f"Lua version constant {const[1]} -> {version}")

        updated = sync_version_default(text, version)
        if updated != text:
            text = updated
            summary.append(f"Driver Version default -> {version}")

        doc = files.get(DOC_PATH, b"")
        # The alternatives without a capture consume comments and tables, including their version history.
        header = next((match for match in DOC_VERSION_RE.finditer(doc) if match[1]), None)
        if header and header[1] != version.encode("ascii"):
            changes[DOC_PATH] = doc[:header.start(1)] + version.encode("ascii") + doc[header.end(1):]
            summary.append(f"documentation header {header[1].decode('ascii')} -> {version}")

    changes[xml_rel] = text.encode("utf-8")
    return (changes, ", ".join(summary)), None


C4SIM = os.path.join(ROOT, "tools", "c4sim")
TEST_SUMMARY = re.compile(r"c4sim \S+: (\d+) passed, (\d+) failed")


def c4sim_check(path, changes):
    """Check the driver and whole simulator suite with the planned source."""
    if os.environ.get("C4SIM_SKIP") == "1":
        return True, []
    sys.path.insert(0, C4SIM)
    import run as c4run
    try:
        lua = c4run.find_lua()
    except SystemExit:
        return True, ["c4sim skipped: lua not found"]
    # Keep any interpreter path relative to the repo when running from a staged copy.
    if os.path.dirname(lua):
        lua = os.path.join(ROOT, lua)
    name = os.path.basename(os.path.normpath(path))
    if not changes:
        return run_c4sim(ROOT, name, lua)

    # Lua tests open drivers by paths relative to the repo, including drivers outside this build.
    with tempfile.TemporaryDirectory(prefix="c4sim-build-") as root:
        staged_drivers = os.path.join(root, "drivers")
        shutil.copytree(DRIVERS, staged_drivers,
                        ignore=lambda directory, _: [name] if directory == DRIVERS else [])
        staged_driver = os.path.join(staged_drivers, name)
        shutil.copytree(path, staged_driver)
        for rel, data in changes.items():
            with open(os.path.join(staged_driver, rel), "wb") as fh:
                fh.write(data)
        shutil.copytree(C4SIM, os.path.join(root, "tools", "c4sim"))
        fixtures = os.path.join(ROOT, "tools", "dls-brain", "tests", "judge_night", "fixtures")
        shutil.copytree(fixtures, os.path.join(root, "tools", "dls-brain", "tests", "judge_night", "fixtures"))
        return run_c4sim(root, name, lua)


def run_c4sim(root, name, lua):
    """Run the driver checks and full suite, including tests grouped by subsystem."""
    runner = os.path.join(root, "tools", "c4sim", "run.py")
    options = dict(cwd=root, env=dict(os.environ, C4SIM_LUA=lua), capture_output=True, text=True)
    sm = subprocess.run([sys.executable, runner, "smoke", name], **options)
    out = [l for l in sm.stdout.splitlines() if l.strip()]
    if sm.returncode != 0 or not any(l.startswith("ok ") for l in out):
        return False, ([l for l in out if l.startswith("ERR")] or [f"ERR c4sim smoke failed for {name}"])[:2]
    cm = subprocess.run([sys.executable, runner, "commands", name], **options)
    cout = [l for l in cm.stdout.splitlines() if l.strip()]
    if cm.returncode != 0:
        return False, ([l for l in cout if l.startswith(("ERR", "FAIL"))] or ["ERR c4sim commands failed for " + name])[:2]
    pm = subprocess.run([sys.executable, runner, "props", name], **options)
    pout = [l for l in pm.stdout.splitlines() if l.strip()]
    if pm.returncode != 0:
        return False, ([l for l in pout if l.startswith(("ERR", "FAIL"))] or ["ERR c4sim props failed for " + name])[:2]
    warns = [l for l in out if l.startswith("warn ")]
    lines = [f"c4sim smoke: ok {name}" + (f" ({len(warns)} warn)" if warns else "")]
    lines.append("c4sim commands: " + (cout[-1] if cout else "ok"))
    lines.append("c4sim props: " + (pout[-1] if pout else "ok"))
    tr = subprocess.run([sys.executable, runner, "test", "all"], **options)
    tout = [l for l in tr.stdout.splitlines() if l.strip()]
    summaries = [m for m in (TEST_SUMMARY.search(l) for l in tout) if m]
    if not summaries:
        return False, [f"ERR c4sim tests did not run for {name}"]
    passed = sum(int(m.group(1)) for m in summaries)
    failed = sum(int(m.group(2)) for m in summaries)
    if tr.returncode != 0 or failed:
        fails = [l for l in tout if l.startswith("FAIL")][:3]
        return False, fails + ([f"ERR c4sim {failed} test(s) failed"] if failed else [])
    lines.append(f"c4sim tests: {passed} passed")
    return True, lines


def build(folder, dry_run=False):
    path = folder if os.path.isdir(folder) else os.path.join(DRIVERS, folder)
    name = os.path.basename(os.path.normpath(path))
    if not os.path.isdir(path):
        print(f"skip {folder}: no such folder")
        return False
    names, files = load_source(path)
    if names is None:
        if not has_driver_files(list(files)):
            print(f"skip {name}: no driver files")
            return True
        print(f"FAIL {name} [file] expected one *_driver.xml and one *_driver.lua (or driver.xml and driver.lua)")
        return False
    xml_rel, lua_rel = names
    xml_path, lua_path = os.path.join(path, xml_rel), os.path.join(path, lua_rel)
    lua_text = files[lua_rel].decode("utf-8-sig", "replace")
    needs_common = bool(REQUIRE_COMMON.search(lua_text))
    if needs_common and not COMMON:
        print(f"skip {name}: needs drivers-common-public. Set C4_COMMON_PUBLIC (see this script's header).")
        return False

    # A wrong or incomplete library folder would give a package that cannot load. Stop before the version bump.
    missing = [rel for rel in COMMON_FILES if needs_common and not os.path.isfile(os.path.join(COMMON, *rel.split("/")))]
    if missing:
        print(f"FAIL {name} [common] C4_COMMON_PUBLIC={COMMON} has no {', '.join(missing)}")
        print(f"REFUSED {name}: library files missing; nothing written, no c4z built")
        return False

    # Check the planned source in memory before writing any changes.
    try:
        bump, why = plan_bump(path)
    except (ValueError, zipfile.BadZipFile) as e:
        print(f"FAIL {name} [b] {e}")
        return False
    changes = {}
    if bump:
        changes, summary = bump
        if dry_run:
            print(f"would bump {name}: {summary}")
    else:
        print(f"no bump {name}: {why}")

    problems, warnings = check_folder(path, overrides=changes)
    for line in warnings:
        print(line)
    if problems:
        for line in problems:
            print(line)
        print(f"REFUSED {name}: pre-flight check failed; nothing written, no c4z built")
        return False
    sim_ok, sim_lines = c4sim_check(path, changes)
    for line in sim_lines:
        print(line)
    if not sim_ok:
        print(f"REFUSED {name}: c4sim check failed; nothing written, no c4z built")
        return False
    if changes and not dry_run:
        for rel, data in changes.items():
            with open(os.path.join(path, rel), "wb") as fh:
                fh.write(data)
        print(f"bumped {name}: {summary}")

    out = os.path.join(DIST, PACKAGE_NAMES.get(name, name) + ".c4z")
    if dry_run:
        print(f"would build {os.path.relpath(out, ROOT)}")
        return True

    # Re-read the XML from disk: it may have just been bumped.
    with open(xml_path, "rb") as fh:
        script_in_pkg = script_name(fh.read())
    os.makedirs(DIST, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(xml_path, "driver.xml")
        z.write(lua_path, script_in_pkg)
        for dirpath, _, fnames in os.walk(path):
            for f in fnames:
                full = os.path.join(dirpath, f)
                rel = os.path.relpath(full, path).replace(os.sep, "/")
                if full in (xml_path, lua_path) or rel.endswith(".md"):
                    continue
                # Helper scripts that live beside the driver (top-level tools/ and build.sh) are not part of the package.
                if rel == "build.sh" or rel.startswith("tools/"):
                    continue
                z.write(full, rel)
        if needs_common:
            for rel in COMMON_FILES:
                z.write(os.path.join(COMMON, *rel.split("/")), "drivers-common-public/" + rel)
    print(f"built {out}")
    return True


def main():
    ap = argparse.ArgumentParser(description="Build Control4 driver packages into c4z/ after pre-flight checks.")
    ap.add_argument("folders", nargs="*", help="driver names (default: every driver)")
    ap.add_argument("--dry-run", action="store_true", help="run the checks and report bumps and builds; write nothing")
    args = ap.parse_args()
    names = args.folders or sorted(d for d in os.listdir(DRIVERS) if os.path.isdir(os.path.join(DRIVERS, d)))
    ok = [build(n, args.dry_run) for n in names]
    sys.exit(0 if all(ok) else 1)


if __name__ == "__main__":
    main()
