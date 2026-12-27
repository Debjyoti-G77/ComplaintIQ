"""Bounded release inventory scanner. Reports filenames and never matched secrets."""

import argparse
import hashlib
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = ".github/release-files.txt"
PUBLIC_AGGREGATE = "public-data/aggregate.json"
PUBLIC_SHA256 = "40078113ee06224287e73572ea3b20efac208802c891b0f037dc84e9188d5499"
# Reviewed captures only. A changed image requires a fresh disclosure review and digest.
REVIEWED_PNG = {
    "docs/images/public-analytics.png": "3a6b77a3ab6d6f37cad79835253e1e0ce97a766d1ab0adddd1c52df54011d83e",
    "docs/images/local-classifier.png": "b132a51609d5ccc32ae9c7bc200466d23ee9b902cd84806c4ed908f3754d7d29",
    "docs/images/local-assistant.png": "9e431a4c2fc8b7cb29917c11ac916f775f71dfbc6eed00497cff768805600a85",
}
ROOT_FILES = {"README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "Dockerfile", ".dockerignore", ".gitignore", ".gitattributes"}
AREAS = {"complaintiq": {".py", ".html", ".js", ".css"}, "tests": {".py"}, "scripts": {".py"},
         "sql": {".sql"}, "docs": {".md", ".json"}, ".github": {".yml", ".yaml"}}
SECRETS = (
    re.compile(rb"-----BEGIN (?:[A-Z ]{0,30} )?PRIVATE KEY-----"),
    re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|AIza[0-9A-Za-z_-]{35}|AKIA[A-Z0-9]{16})\b"),
    re.compile(rb'"(?:private_key|refresh_token|client_secret)"\s*:\s*"[^"\r\n]{16,}"'),
)
MACHINE_PATH = re.compile(rb"(?i)(?:[A-Z]:[/\\]Users[/\\]|/home/)[A-Za-z0-9_.-]+[/\\]")
PROJECT_IDENTIFIER = re.compile(rb"\b[a-z]+-set-[0-9]{6}\b")


def allowed(relative):
    if relative.as_posix() in {INVENTORY, PUBLIC_AGGREGATE} or relative.as_posix() in REVIEWED_PNG:
        return True
    parts = relative.parts
    if len(parts) == 1:
        return relative.name in ROOT_FILES or bool(re.fullmatch(r"requirements[-a-z.]+\.(?:txt|in)", relative.name))
    return (relative.suffix in AREAS.get(parts[0], ()) and not any(
        part.startswith(".") or part in ("__pycache__", "credentials", "secrets") for part in parts[1:]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tracked", action="store_true")
    args = parser.parse_args()
    if args.tracked:
        raw = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
        paths = [Path(name.decode()) for name in raw.split(b"\0") if name]
        ignored = subprocess.check_output(["git", "ls-files", "-ci", "--exclude-standard", "-z"], cwd=ROOT)
        approved = subprocess.check_output(["git", "show", f":{INVENTORY}"], cwd=ROOT).decode().splitlines()
        if sorted(approved) != sorted(path.as_posix() for path in paths):
            parser.error("Git index differs from the explicit release inventory")
        if ignored:
            print("Blocked: tracked files match ignore rules")
    else:
        ignored = b""
        paths = [path.relative_to(ROOT) for area in AREAS for path in (ROOT / area).rglob("*")
                 if path.is_file() and allowed(path.relative_to(ROOT))]
        paths.extend(path.relative_to(ROOT) for path in ROOT.iterdir() if path.is_file() and allowed(path.relative_to(ROOT)))
    errors = int(bool(ignored))
    for relative in sorted(paths):
        path = ROOT / relative
        if not allowed(relative) or path.is_symlink():
            print(f"Blocked path or size: {relative}")
            errors += 1
            continue
        if args.tracked:
            entry = subprocess.check_output(["git", "ls-files", "--stage", "--", relative.as_posix()], cwd=ROOT)
            if not entry.startswith((b"100644 ", b"100755 ")):
                print(f"Blocked non-regular staged file: {relative}")
                errors += 1
                continue
            data = subprocess.check_output(["git", "show", f":{relative.as_posix()}"], cwd=ROOT)
        else:
            data = path.read_bytes()
        if relative.as_posix() == PUBLIC_AGGREGATE and (
            len(data) != 4362 or hashlib.sha256(data).hexdigest() != PUBLIC_SHA256
        ):
            print(f"Blocked unapproved aggregate digest: {relative}")
            errors += 1
        image_digest = REVIEWED_PNG.get(relative.as_posix())
        if image_digest is not None and (
            not data.startswith(b"\x89PNG\r\n\x1a\n") or hashlib.sha256(data).hexdigest() != image_digest
        ):
            print(f"Blocked unapproved screenshot digest or format: {relative}")
            errors += 1
        if len(data) > 1_000_000 or (image_digest is None and b"\0" in data) or any(pattern.search(data) for pattern in SECRETS):
            print(f"Blocked possible binary, secret or oversized file: {relative}")
            errors += 1
        if MACHINE_PATH.search(data) or PROJECT_IDENTIFIER.search(data):
            print(f"Blocked possible private identifier: {relative}")
            errors += 1
    print(f"Scanned {len(paths)} {'tracked files' if args.tracked else 'candidate source files'}; blockers: {errors}")
    raise SystemExit(bool(errors))


if __name__ == "__main__":
    main()
