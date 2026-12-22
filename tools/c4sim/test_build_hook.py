"""Regression checks for the c4sim hook in tools/build_c4z.py.

Each case copies tools/ and one small driver into a temp repo, so no real driver file or c4z/ output is touched.
Run: python tools/c4sim/test_build_hook.py -v   (needs git for preflight and lua for the simulator cases)
"""
import glob
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
DRIVER = "unifi-outlet"
BROKEN_SYNTAX = "\nlocal = = 1\n"
BROKEN_LOAD = "\nerror('probe boom')\n"


def make_repo(tmp):
    shutil.copytree(os.path.join(REPO, "tools"), os.path.join(tmp, "tools"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    os.makedirs(os.path.join(tmp, "c4z"))
    # The build hook runs the whole c4sim suite, so every driver the tests load must exist.
    shutil.copytree(os.path.join(REPO, "drivers"), os.path.join(tmp, "drivers"))
    return tmp


def driver_lua(tmp):
    return glob.glob(os.path.join(tmp, "drivers", DRIVER, "*_driver.lua"))[0]


def build(tmp, env=None, code=None):
    script = os.path.join(tmp, "tools", "build_c4z.py")
    if code is None:
        cmd = [sys.executable, script, DRIVER]
    else:
        cmd = [sys.executable, "-c", code]
    return subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, env=env)


class BuildHookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="c4hook_")
        make_repo(self.tmp)
        self.c4z = os.path.join(self.tmp, "c4z", "UniFi_Outlet.c4z")
        with open(driver_lua(self.tmp), "rb") as fh:
            self.orig = fh.read()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _mutate(self, extra):
        with open(driver_lua(self.tmp), "wb") as fh:
            fh.write(self.orig + extra.encode("utf-8"))

    def test_clean_driver_builds(self):
        r = build(self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("c4sim smoke: ok", r.stdout)
        self.assertTrue(os.path.isfile(self.c4z))

    def test_syntax_error_refused_and_no_c4z(self):
        self._mutate(BROKEN_SYNTAX)
        r = build(self.tmp)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("REFUSED", r.stdout)
        self.assertFalse(os.path.exists(self.c4z))

    def test_load_error_refused_and_existing_c4z_kept(self):
        self.assertEqual(build(self.tmp).returncode, 0)  # a real, valid prior c4z
        with open(self.c4z, "rb") as fh:
            prior = fh.read()
        self._mutate(BROKEN_LOAD)
        r = build(self.tmp)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("c4sim check failed", r.stdout)
        with open(self.c4z, "rb") as fh:
            self.assertEqual(fh.read(), prior)

    def _build_moenshower(self, library):
        env = dict(os.environ, C4_COMMON_PUBLIC=library, C4SIM_SKIP="1")
        return subprocess.run([sys.executable, os.path.join(self.tmp, "tools", "build_c4z.py"), "moenshower"],
                              cwd=self.tmp, capture_output=True, text=True, env=env)

    def test_missing_common_library_refused_before_any_write(self):
        # The existing package differs from the source, so a build would bump the version.
        folder = Path(self.tmp, "drivers", "moenshower")
        package = Path(self.tmp, "c4z", "moenshower.c4z")
        shutil.copy(os.path.join(REPO, "c4z", "moenshower.c4z"), package)
        lua = next(folder.glob("*.lua"))
        lua.write_bytes(lua.read_bytes() + b"\n-- changed\n")
        before = {p: p.read_bytes() for p in (package, lua, folder / "driver.xml")}
        library = Path(self.tmp, "library")
        for state in ("absent", "incomplete"):
            if state == "incomplete":
                (library / "global").mkdir(parents=True)
                (library / "global" / "lib.lua").write_text("return true\n")
            r = self._build_moenshower(str(library))
            self.assertEqual(r.returncode, 1, f"{state}: {r.stdout}{r.stderr}")
            self.assertIn("module/websocket.lua", r.stdout)
            self.assertEqual({p: p.read_bytes() for p in before}, before, f"{state}: nothing written")

    def test_complete_common_library_is_packed(self):
        names = ["global/handlers.lua", "global/lib.lua", "global/timer.lua", "global/url.lua",
                 "module/json.lua", "module/metrics.lua", "module/websocket.lua"]
        library = Path(self.tmp, "library")
        for name in names:
            (library / name).parent.mkdir(parents=True, exist_ok=True)
            (library / name).write_text("return true\n")
        r = self._build_moenshower(str(library))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with zipfile.ZipFile(os.path.join(self.tmp, "c4z", "moenshower.c4z")) as z:
            self.assertEqual([n for n in names if "drivers-common-public/" + n not in z.namelist()], [])

    def test_dry_run_simulates_planned_version_repair(self):
        driver = "haiku-senseme-fan"
        root = Path(self.tmp)
        package = root / "c4z" / "Haiku_SenseME_Fan.c4z"
        shutil.copyfile(Path(REPO) / "c4z" / package.name, package)
        source = root / "drivers" / driver
        xml = source / "Haiku_SenseME_Fan_driver.xml"
        xml_text = xml.read_text()
        version = ET.fromstring(xml_text).findtext("version")
        default = f"<default>{version}</default>"
        self.assertIn(default, xml_text)
        # Only the proposed bump has matching Lua and XML labels.
        xml.write_text(xml_text.replace(default, "<default>1</default>", 1))
        files = [package, *(p for p in source.rglob("*") if p.is_file())]
        before = [p.read_bytes() for p in files]

        r = subprocess.run([sys.executable, root / "tools" / "build_c4z.py", "--dry-run", driver],
                           cwd=root, capture_output=True, text=True)

        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"would bump {driver}: <version> {version} -> {int(version) + 1}", r.stdout)
        self.assertIn("c4sim tests:", r.stdout)
        self.assertEqual([p.read_bytes() for p in files], before)

    def test_no_lua_skips_smoke_and_still_builds(self):
        git_dir = os.path.dirname(shutil.which("git") or "")
        path = os.pathsep.join(p for p in (git_dir, os.path.dirname(sys.executable),
                                           os.environ.get("SystemRoot", r"C:\Windows") + r"\System32") if p)
        if shutil.which("lua", path=path):
            self.skipTest("a lua is reachable from the stripped PATH")
        env = dict(os.environ, PATH=path)
        code = ("import sys; sys.path[:0] = [r'%s', r'%s']; import run; run.LUA_WIN = r'C:\\__none__\\lua.exe'; "
                "import build_c4z as b; sys.exit(0 if b.build('%s') else 1)"
                % (os.path.join(self.tmp, "tools"), os.path.join(self.tmp, "tools", "c4sim"), DRIVER))
        r = build(self.tmp, env=env, code=code)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("c4sim skipped: lua not found", r.stdout)
        self.assertTrue(os.path.isfile(self.c4z))


class VersionLabelTests(unittest.TestCase):
    """Real build/preflight runs against disposable source and package fixtures."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="c4labels_")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "tools").mkdir()
        for name in ("build_c4z.py", "check_c4z.py", "check_public.py"):
            shutil.copy2(os.path.join(REPO, "tools", name), self.root / "tools" / name)
        (self.root / "c4z").mkdir()
        self.driver = self.root / "drivers" / "version-fixture"
        (self.driver / "www").mkdir(parents=True)
        self.package = self.root / "c4z" / "version-fixture.c4z"

    def fixture(self, version="7", declaration="local  DRIVER_VERSION  =  '7'"):
        self.xml = self.driver / "fixture_driver.xml"
        self.lua = self.driver / "fixture_driver.lua"
        self.doc = self.driver / "www" / "documentation.html"
        self.xml.write_text(
            '<devicedata><version>7</version><modified>01/01/2020 01:00 PM</modified>'
            '<script file="fixture.lua"/><properties><property><name>Driver Version</name>'
            '<type>STRING</type><default>' + version + '</default></property></properties></devicedata>')
        self.lua.write_text(declaration + "\nfunction OnDriverInit()\n"
                            "  C4:UpdateProperty('Driver Version', " +
                            ("DRIVER_VERSION" if "DRIVER_VERSION" in declaration else "VERSION") + ")\nend\n"
                            "function OnPropertyChanged(name) end\n")
        self.history = '<table><tr><td><p>Driver version 6</p></td></tr></table>\n'
        self.doc.write_text(self.history + '<h1>Driver version ' + version + '</h1>\n')
        with zipfile.ZipFile(self.package, "w") as package:
            package.write(self.xml, "driver.xml")
            package.write(self.lua, "fixture.lua")
            package.write(self.doc, "www/documentation.html")
        # A real source edit triggers the bump without changing a version label.
        with self.lua.open("a") as lua:
            lua.write("-- source changed\n")

    def run_build(self, dry_run=False):
        command = [sys.executable, str(self.root / "tools" / "build_c4z.py"), "version-fixture"]
        if dry_run:
            command.append("--dry-run")
        return subprocess.run(command, cwd=self.root, capture_output=True, text=True,
                              env=dict(os.environ, C4SIM_SKIP="1"))

    def snapshot(self):
        return {str(p.relative_to(self.root)): p.read_bytes()
                for p in self.driver.rglob("*") if p.is_file()} | {"package": self.package.read_bytes()}

    def test_integer_labels_sync_and_rebuild_does_not_bump(self):
        for declaration in ("local  DRIVER_VERSION  =  '7'", 'DRIVER_VERSION = "7"',
                            "local VERSION = '7'"):
            with self.subTest(declaration=declaration):
                self.fixture(declaration=declaration)
                result = self.run_build()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(ET.parse(self.xml).findtext("version"), "8")
                self.assertEqual(ET.parse(self.xml).findtext("properties/property/default"), "8")
                self.assertEqual(self.lua.read_text().splitlines()[0], declaration.replace("7", "8"))
                self.assertEqual(self.doc.read_text(), self.history + '<h1>Driver version 8</h1>\n')
                with zipfile.ZipFile(self.package) as package:
                    self.assertEqual(package.read("fixture.lua"), self.lua.read_bytes())
                    self.assertEqual(package.read("www/documentation.html"), self.doc.read_bytes())
                    self.assertEqual(package.read("driver.xml"), self.xml.read_bytes())
                before = self.snapshot()
                result = self.run_build()
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("no bump version-fixture", result.stdout)
                self.assertEqual(self.snapshot(), before)

    def test_semver_labels_stay_hand_managed(self):
        self.fixture("1.0.7", 'local DRIVER_VERSION = "1.0.7"')
        before = self.snapshot()
        result = self.run_build(dry_run=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("would bump version-fixture: <version> 7 -> 8", result.stdout)
        for label in ("Lua version constant", "Driver Version default", "documentation header"):
            self.assertNotIn(label, result.stdout)
        self.assertEqual(self.snapshot(), before)
        result = self.run_build()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(ET.parse(self.xml).findtext("version"), "8")
        self.assertEqual(ET.parse(self.xml).findtext("properties/property/default"), "1.0.7")
        self.assertEqual(self.lua.read_bytes(), before["drivers/version-fixture/fixture_driver.lua"])
        self.assertEqual(self.doc.read_bytes(), before["drivers/version-fixture/www/documentation.html"])
        result = self.run_build()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("no bump version-fixture", result.stdout)

    def test_dry_run_writes_nothing(self):
        self.fixture()
        before = self.snapshot()
        result = self.run_build(dry_run=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("would bump version-fixture", result.stdout)
        for change in ("Lua version constant 7 -> 8", "Driver Version default -> 8",
                       "documentation header 7 -> 8"):
            self.assertIn(change, result.stdout)
        self.assertEqual(self.snapshot(), before)

    def test_failed_preflight_writes_nothing(self):
        self.fixture()
        # Refuse the planned labels when the real f and g checks find other errors.
        self.lua.write_text(self.lua.read_text().replace(
            "  C4:UpdateProperty('Driver Version', DRIVER_VERSION)\n", ""))
        with self.doc.open("a") as doc:
            doc.write("<p>Driver version 1.2.3</p>\n")
        before = self.snapshot()
        result = self.run_build()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[f]", result.stdout)
        self.assertIn("[g]", result.stdout)
        self.assertIn("REFUSED", result.stdout)
        # Snapshot includes every source file and the existing archive bytes.
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
