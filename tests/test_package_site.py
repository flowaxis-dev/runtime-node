import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import package_site  # noqa: E402
from package_site import build, check_app, main, pack, public  # noqa: E402

EXAMPLE = ROOT / "examples/site"
OUTPUT = "dist/site/browser"


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.app = shutil.copytree(EXAMPLE, self.base / "app", ignore=shutil.ignore_patterns("node_modules", "dist"))

    def edit(self, name, change):
        data = json.loads((self.app / name).read_text())
        change(data)
        (self.app / name).write_text(json.dumps(data))


class InputTests(Case):
    def test_the_example_is_accepted(self):
        for stage in ("all", "build", "test"):
            check_app(self.app, stage)

    def test_dependencies_come_from_the_registry_with_a_hash(self):
        def package(**values):
            return lambda data: data["packages"].__setitem__("node_modules/x", {
                "resolved": "https://registry.npmjs.org/x/-/x-1.0.0.tgz", "integrity": "sha512-" + "A" * 86 + "==", **values})
        self.edit("package-lock.json", package())
        check_app(self.app, "all")
        for values in ({"resolved": "git+ssh://git@github.com/x/x.git#1"}, {"resolved": "https://registry.npmjs.org.evil.example/x.tgz"},
                       {"resolved": "file:x.tgz"}, {"resolved": None}, {"integrity": None}, {"integrity": "sha1-" + "A" * 27 + "="},
                       {"link": True}):
            self.edit("package-lock.json", package(**values))
            with self.subTest(values), self.assertRaisesRegex(ValueError, "node_modules/x"):
                check_app(self.app, "all")

    def test_workspaces_and_old_lockfiles(self):
        self.edit("package-lock.json", lambda data: data["packages"].__setitem__("libs/a", {}))
        with self.assertRaisesRegex(ValueError, "workspaces"):
            check_app(self.app, "all")
        self.edit("package-lock.json", lambda data: data.update(lockfileVersion=1))
        with self.assertRaisesRegex(ValueError, "lockfileVersion"):
            check_app(self.app, "all")

    def test_npmrc(self):
        path = self.app / ".npmrc"
        path.write_text("# comment\nlegacy-peer-deps=true\n\n")
        check_app(self.app, "all")
        for line in ("registry=https://evil.example/", "ignore-scripts=false", "script-shell = /tmp/x", "//registry.npmjs.org/:_authToken=x", "@x:registry=https://evil.example"):
            path.write_text(line)
            with self.subTest(line), self.assertRaisesRegex(ValueError, "npmrc"):
                check_app(self.app, "all")

    def test_scripts_links_and_committed_output(self):
        self.edit("package.json", lambda data: data["scripts"].pop("test"))
        check_app(self.app, "build")
        with self.assertRaisesRegex(ValueError, "script test"):
            check_app(self.app, "all")
        (self.app / "npm-shrinkwrap.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "shrinkwrap"):
            check_app(self.app, "build")
        (self.app / "npm-shrinkwrap.json").unlink()
        (self.app / "node_modules").mkdir()
        with self.assertRaisesRegex(ValueError, "node_modules"):
            check_app(self.app, "build")
        (self.app / "node_modules").rmdir()
        (self.app / "a").symlink_to("/etc/passwd")
        with self.assertRaisesRegex(ValueError, "links"):
            check_app(self.app, "build")


class BuildEnvTests(unittest.TestCase):
    def test_only_public_names_with_plain_values(self):
        self.assertEqual(public("{}"), {})
        self.assertEqual(public('{"PUBLIC_SITE_URL": "https://www.example.com/a?b=\u00e9"}'), {"PUBLIC_SITE_URL": "https://www.example.com/a?b=\u00e9"})
        for text in ("", "[]", "null", "{", '{"PATH": "x"}', '{"NODE_OPTIONS": "x"}', '{"XPUBLIC_A": "x"}', '{"PUBLIC_": "x"}', '{"PUBLIC_a": "x"}',
                     '{"PUBLIC_A\\n": "x"}', '{"PUBLIC_A": 1}', '{"PUBLIC_A": ""}', '{"PUBLIC_A": "a\\nb"}', '{"PUBLIC_A": "a\\u0000"}',
                     json.dumps({"PUBLIC_A": "x" * 1025}), json.dumps({f"PUBLIC_{index}": "x" for index in range(21)})):
            with self.subTest(text[:40]), self.assertRaisesRegex(ValueError, "build variables"):
                public(text)


class PackTests(Case):
    def site(self, **files):
        folder = Path(tempfile.mkdtemp(dir=self.base))
        for name, body in {"index.html": "x", **files}.items():
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
        return folder

    def test_the_same_files_give_the_same_bytes(self):
        one, two = self.site(**{"a/b.js": "1", "c.js": "2"}), self.site(**{"c.js": "2", "a/b.js": "1"})
        self.assertEqual(pack(one), pack(two))
        self.assertEqual(zipfile.ZipFile(io.BytesIO(pack(one))).namelist(), ["a/b.js", "c.js", "index.html"])

    def test_names(self):
        pack(self.site(**{".well-known/security.txt": "x", "a.b-c_d~1@2x.png": "x"}))
        for name in (".env", "a/.git/config", "a b.html", "é.html", "a+b.js", "a%2f.js", ".well-known"):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "file names"):
                pack(self.site(**{name: "x"}))

    def test_refused_output(self):
        with self.assertRaisesRegex(ValueError, "output directory"):
            pack(self.base / "missing")
        folder = self.site()
        (folder / "link.html").symlink_to("/etc/passwd")
        with self.assertRaisesRegex(ValueError, "link"):
            pack(folder)
        (folder / "link.html").unlink()
        (folder / "index.html").rename(folder / "index.js")
        with self.assertRaisesRegex(ValueError, "no HTML"):
            pack(folder)

    def test_limits(self):
        for name, value in (("MAX_FILES", 1), ("MAX_BYTES", 1)):
            before = getattr(package_site, name)
            setattr(package_site, name, value)
            self.addCleanup(setattr, package_site, name, before)
            with self.subTest(name), self.assertRaisesRegex(ValueError, "more than"):
                pack(self.site(**{"a.js": "x"}))
            setattr(package_site, name, before)


class NpmTests(Case):
    """Real npm against the public registry."""

    def test_reproducible_build(self):
        first, second = self.base / "1.zip", self.base / "2.zip"
        main([str(self.app), str(first), "--output", OUTPUT])
        main([str(self.app), str(second), "--output", OUTPUT, "--stage", "build"])
        self.assertEqual(hashlib.sha256(first.read_bytes()).digest(), hashlib.sha256(second.read_bytes()).digest())
        names = zipfile.ZipFile(first).namelist()
        self.assertIn("index.csr.html", names)
        self.assertIn("legal/terms/index.html", names)
        self.assertRegex(" ".join(names), r"main-[A-Z0-9]{8}\.js")
        self.assertFalse((self.app / "node_modules").exists())

    def test_install_scripts_do_not_run(self):
        # npm runs these for the application itself unless scripts are off, and the same switch covers the dependencies.
        self.edit("package.json", lambda data: data["scripts"].update(preinstall="exit 1", postinstall="exit 1", prepare="exit 1"))
        main([str(self.app), "--stage", "test"])

    def test_failures(self):
        self.edit("package.json", lambda data: data["scripts"].update(test="exit 1"))
        with self.assertRaisesRegex(ValueError, "npm run test failed"):
            main([str(self.app), str(self.base / "x.zip"), "--output", OUTPUT])
        self.assertFalse((self.base / "x.zip").exists())
        self.edit("package-lock.json", lambda data: data["packages"]["node_modules/esbuild"].update(integrity="sha512-" + "A" * 86 + "=="))
        with self.assertRaisesRegex(ValueError, "npm ci"):
            build(self.app, OUTPUT)

    def test_the_build_gets_the_variables_and_the_test_does_not(self):
        show = "node -e \"require('fs').writeFileSync('dist/site/browser/env.txt', process.env.PUBLIC_SITE_URL || 'none')\""
        self.edit("package.json", lambda data: data["scripts"].update(build="node scripts/build.mjs && " + show,
                                                                      test="node -e \"process.exit(process.env.PUBLIC_SITE_URL ? 1 : 0)\""))
        digests = set()
        for index, address in enumerate(("https://sandbox.example.com", "https://www.example.com")):
            path = self.base / f"{index}.zip"
            main([str(self.app), str(path), "--output", OUTPUT, "--build-env", json.dumps({"PUBLIC_SITE_URL": address}), "--stage", "all" if index else "build"])
            self.assertEqual(zipfile.ZipFile(path).read("env.txt").decode(), address)
            digests.add(hashlib.sha256(path.read_bytes()).digest())
        self.assertEqual(len(digests), 2)

    def test_the_environment_of_the_runner_stays_out(self):
        self.edit("package.json", lambda data: data["scripts"].update(test="node -e \"process.exit(process.env.GITHUB_TOKEN || process.env.ACTIONS_RUNTIME_TOKEN ? 1 : 0)\""))
        done = subprocess.run([sys.executable, str(ROOT / "tools/package_site.py"), str(self.app), "--stage", "test"],
                              env={**os.environ, "GITHUB_TOKEN": "x", "ACTIONS_RUNTIME_TOKEN": "x"}, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
