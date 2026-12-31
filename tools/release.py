"""Build from an explicit file list. Publish only a clean, pushed main branch."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src/backend"))
from core.updates import REPO, parse_manifest, version_tuple

SHARED = [
    "build/version.json", "src/frontend/index.html", "src/frontend/app.js",
    "src/frontend/style.css", "src/backend/core/updates.py",
    "src/backend/core/profiles.py", "src/backend/core/queue.py",
]
WINDOWS = SHARED + [
    "Start.cmd", "README.md", "src/backend/app.py", "src/backend/core/__init__.py",
    "src/backend/core/engine.py", "src/backend/core/settings.py",
]


def build(notes):
    version = json.loads((ROOT / "build/version.json").read_text("utf-8-sig"))["version"]
    version_tuple(version)
    out = ROOT / "dist" / version
    out.mkdir(parents=True, exist_ok=True)
    packages = {}
    files = []
    for variant, entries in (("desktop", SHARED), ("windows", WINDOWS)):
        target = out / f"AudioWorkshop-{version}-{variant}.zip"
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in entries:
                source = ROOT / name
                if source.resolve() != source or not source.is_file():
                    raise ValueError(name)
                data = source.read_bytes()
                if name.endswith(".cmd"):
                    data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
                archive.writestr(name, data)
        packages[variant] = dict(name=target.name, size=target.stat().st_size,
                                 sha256=hashlib.sha256(target.read_bytes()).hexdigest())
        files.append(target)
    manifest = out / "latest.json"
    manifest.write_text(json.dumps(dict(schema=1, version=version, notes=notes, packages=packages),
                                   ensure_ascii=False, indent=2), encoding="utf-8")
    for variant in packages:
        parse_manifest(manifest.read_bytes(), variant)
    return version, files + [manifest]


def run(*args):
    return subprocess.check_output(args, cwd=ROOT, encoding="utf-8").strip()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--notes", required=True)
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--gh", default=shutil.which("gh") or "gh")
    args = parser.parse_args()
    if not 1 <= len(args.notes.strip()) <= 1200:
        sys.exit("请填写 1 到 1200 个字符的更新说明。")
    if args.publish:
        if run("git", "status", "--porcelain") or run("git", "branch", "--show-current") != "main":
            sys.exit("请先提交 main 分支的全部改动。")
        commit = run("git", "rev-parse", "HEAD")
        remote = run(args.gh, "api", f"repos/{REPO}/commits/main", "--jq", ".sha")
        if commit != remote:
            sys.exit("请确认本地 main 已推送。")
        for entry in WINDOWS:
            run("git", "ls-files", "--error-unmatch", entry)
    subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"],
                   cwd=ROOT, check=True)
    version, files = build(args.notes)
    print(*files, sep="\n", flush=True)
    if args.publish:
        tag = "v" + version
        # Draft first so clients never see a release with only some assets.
        run(args.gh, "release", "create", tag, *map(str, files), "--repo", REPO,
            "--draft", "--target", commit, "--title", f"音频工坊 {tag}", "--notes", args.notes)
        print(run(args.gh, "release", "edit", tag, "--repo", REPO, "--draft=false", "--latest"))
