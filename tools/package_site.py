"""Test and build a static site from a lockfile, and pack the output as one reproducible ZIP.

Standard library only. Run it on a disposable runner without credentials: npm runs code of the application.
Dependencies come from the public npm registry with the hashes of package-lock.json, and none of their install
scripts runs. The scripts `test` and `build` of package.json are the only commands.
"""
import argparse
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

REGISTRY = "https://registry.npmjs.org/"
# Settings that change how npm resolves a tree, and nothing about where packages come from or what runs.
SETTINGS = {"audit", "engine-strict", "fund", "legacy-peer-deps", "save-exact", "strict-peer-deps"}
SEGMENT = r"[A-Za-z0-9_~@-][A-Za-z0-9._~@-]*"
# The same rule as in cloud-aws and iac-opentofu. Names stay equal in a URL, a CloudFront function and an S3 key.
NAME = re.compile(rf"(?:\.well-known/)?{SEGMENT}(?:/{SEGMENT})*")
# No token of the runner reaches npm. The proxy and its certificate are for runners inside a company network.
KEEP = ("PATH", "CHROME_BIN", "LANG", "HTTPS_PROXY", "NO_PROXY", "NODE_EXTRA_CA_CERTS")
# Variables of one environment for the build. The same rule as build-env in the pipeline-v2 contract of core.
PUBLIC = re.compile(r"PUBLIC_[A-Z0-9_]{1,57}")
MAX_FILES, MAX_BYTES = 5000, 250 * 1024 ** 2


def check_lock(app):
    """Refuse a dependency that is not a hashed package of the public registry."""
    lock = json.loads((app / "package-lock.json").read_text(encoding="utf-8"))
    if lock.get("lockfileVersion") not in (2, 3) or not isinstance(lock.get("packages"), dict):
        raise ValueError("package-lock.json needs lockfileVersion 2 or 3")
    for path, item in lock["packages"].items():
        if not path or item.get("inBundle"):
            continue  # the application itself, and files inside the archive of another package
        if item.get("link") or not path.startswith("node_modules/"):
            raise ValueError(f"{path}: workspaces and local packages are not supported")
        if not str(item.get("resolved", "")).startswith(REGISTRY):
            raise ValueError(f"{path}: only packages of {REGISTRY} are supported")
        if not re.search(r"(^|\s)sha512-[A-Za-z0-9+/]{86}==", str(item.get("integrity", ""))):
            raise ValueError(f"{path}: the lockfile has no SHA-512")


def check_settings(app):
    path = app / ".npmrc"
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        line = line.strip()
        if line and line[0] not in "#;" and line.partition("=")[0].strip() not in SETTINGS:
            raise ValueError(".npmrc may only set " + ", ".join(sorted(SETTINGS)))


def check_app(app, stage):
    if app.is_symlink() or any(path.is_symlink() for path in app.rglob("*")):
        raise ValueError("links are not supported")
    if (app / "node_modules").exists():
        raise ValueError("node_modules must not be committed")
    if (app / "npm-shrinkwrap.json").exists():
        raise ValueError("npm-shrinkwrap.json would replace package-lock.json")
    scripts = json.loads((app / "package.json").read_text(encoding="utf-8")).get("scripts") or {}
    for name in ("test", "build") if stage == "all" else (stage,):
        if not str(scripts.get(name, "")).strip():
            raise ValueError(f"package.json needs the script {name}")
    check_lock(app)
    check_settings(app)


def environment(home):
    env = {key: os.environ[key] for key in KEEP if key in os.environ}
    return {**env, "HOME": str(home), "TMPDIR": str(home), "CI": "true", "NG_CLI_ANALYTICS": "false",
            "npm_config_cache": str(home / "npm"), "npm_config_update_notifier": "false"}


def public(text):
    """Read the variables that pipeline.yaml lists for the build. They end up in the files of the site."""
    try:
        values = json.loads(text)
    except ValueError:
        values = None
    if not isinstance(values, dict) or len(values) > 20 or not all(
            PUBLIC.fullmatch(name) and isinstance(value, str) and 0 < len(value) <= 1024 and value.isprintable() for name, value in values.items()):
        raise ValueError("the build variables need a JSON object with up to 20 names PUBLIC_* and text of up to 1024 characters")
    return values


def npm(app, home, *arguments, seconds=600, extra=None):
    if subprocess.run(["npm", *arguments], cwd=app, env={**environment(home), **(extra or {})}, stdin=subprocess.DEVNULL, timeout=seconds).returncode:
        raise ValueError(f"npm {' '.join(arguments[:2])} failed")


def install(source, folder):
    """Work on a copy, so that a test cannot change what the build reads."""
    app, home = folder / "app", folder / "home"
    shutil.copytree(source, app)
    home.mkdir()
    before = (app / "package-lock.json").read_bytes()
    npm(app, home, "ci", "--ignore-scripts", "--no-audit", "--no-fund", f"--registry={REGISTRY}")
    if (app / "package-lock.json").read_bytes() != before:
        raise ValueError("package-lock.json changed")
    return app, home


def pack(output):
    """ZIP bytes that depend only on the names and the contents of the files."""
    if output.is_symlink() or not output.is_dir():
        raise ValueError("the build did not create the output directory of pipeline.yaml")
    files, size = {}, 0
    for path in output.rglob("*"):
        if path.is_symlink():
            raise ValueError("the build output has a link")
        if path.is_file():
            name = path.relative_to(output).as_posix()
            if not NAME.fullmatch(name):
                raise ValueError(f"{name!r}: use letters, digits and . _ ~ @ - in file names, and no hidden files")
            files[name] = path
            size += path.stat().st_size
    if len(files) > MAX_FILES or size > MAX_BYTES:
        raise ValueError(f"the site has more than {MAX_FILES} files or {MAX_BYTES >> 20} MiB")
    if not any(name.endswith(".html") for name in files):
        raise ValueError("the build output has no HTML file")
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, files[name].read_bytes())
    return body.getvalue()


def directory(app, name):
    if not NAME.fullmatch(name):
        raise ValueError("invalid output directory")
    return app / name


def build(source, name, extra=None):
    with tempfile.TemporaryDirectory() as folder:
        app, home = install(source, Path(folder).resolve())
        if directory(app, name).exists():
            raise ValueError("the output directory must not be committed")
        npm(app, home, "run", "build", extra=extra)
        return pack(directory(app, name))


def test(source):
    with tempfile.TemporaryDirectory() as folder:
        npm(*install(source, Path(folder).resolve()), "run", "test")


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("zip", type=Path, nargs="?", help="where to write the ZIP, not needed for --stage test")
    parser.add_argument("--output", help="directory that the build creates, relative to the application")
    parser.add_argument("--build-env", default="{}", help="JSON object with variables PUBLIC_* for npm run build, and only for it")
    parser.add_argument("--stage", choices=["all", "build", "test"], default="all")
    args = parser.parse_args(arguments)
    if args.stage != "test" and not (args.zip and args.output):
        parser.error("the build needs a ZIP and --output")
    extra = public(args.build_env)
    check_app(args.app, args.stage)
    if args.stage != "build":
        test(args.app)
    if args.stage != "test":
        with args.zip.open("xb") as stream:
            stream.write(build(args.app, args.output, extra))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        sys.exit("site build failed: " + " ".join(str(error).split())[:300])
