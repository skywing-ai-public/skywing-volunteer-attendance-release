"""Produce and audit a ZIP and SHA-256 manifest from one clean Git commit."""

import argparse
import hashlib
import json
import re
import struct
import subprocess
import zipfile
from pathlib import Path, PurePosixPath

PREFIX = "volunteer-attendance-1.0.0/"
PUBLIC_RULES = {
    "private key material": rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    "GitHub token": rb"\b(?:gh[pousr]_[a-zA-Z0-9]{30,}|github_pat_[a-zA-Z0-9_]{30,})\b",
    "LINE subject literal": rb"\bU[a-f0-9]{32}\b",
    "LINE menu identifier": rb"\brichmenu-[a-f0-9]{32}\b",
    "personal home path": rb"(?:[A-Za-z]:[/\\]Users[/\\]|/home/[a-z][a-z0-9_-]+/)",
}
TEXT_EXTENSIONS = {".py", ".txt", ".md", ".yml", ".conf", ".example"}
ALLOWED_PNG_CHUNKS = {b"IHDR", b"IDAT", b"IEND", b"sRGB", b"gAMA", b"pHYs", b"cHRM"}


def git(*args):
    return subprocess.check_output(["git", *args])


def verify_png(blob):
    offset = 8
    if blob[:offset] != b"\x89PNG\r\n\x1a\n":
        raise SystemExit("Invalid PNG asset")
    while offset + 12 <= len(blob):
        size, kind = struct.unpack("!I4s", blob[offset:offset + 8])
        offset += size + 12
        if kind not in ALLOWED_PNG_CHUNKS or offset > len(blob):
            raise SystemExit("PNG has unsupported metadata or invalid chunks")
        if kind == b"IEND" and offset == len(blob):
            return
    raise SystemExit("PNG has trailing data or no terminator")


def scan(name, payload, rules):
    matches = [(label, len(pattern.findall(payload))) for label, pattern in rules.items()]
    found = [(label, count) for label, count in matches if count]
    if found:
        for label, count in found:
            print(f"{label} | {name} | {count}")
        raise SystemExit("Unexpected content matched sanitization scan")


def tree_files(commit):
    files = {}
    for entry in git("ls-tree", "-rz", commit).split(b"\0"):
        if not entry:
            continue
        metadata, path_bytes = entry.split(b"\t")
        mode, kind, obj = metadata.decode().split()
        path = path_bytes.decode()
        name = PurePosixPath(path)
        if (mode != "100644" or kind != "blob" or name.is_absolute() or ".." in name.parts
                or (name.suffix not in TEXT_EXTENSIONS | {".png"}
                    and name.name not in {"LICENSE", "NOTICE", ".gitignore", ".gitattributes"})):
            raise SystemExit(f"Non-release path or object mode: {path}")
        files[path] = git("cat-file", "blob", obj)
    return files


def bundle(output, extra_rules=None):
    rules = {label: re.compile(pattern, re.I) for label, pattern in PUBLIC_RULES.items()}
    if extra_rules:
        for index, line in enumerate(extra_rules.read_bytes().splitlines(), 1):
            if line:
                rules[f"private comparison rule {index}"] = re.compile(re.escape(line), re.I)
    commit = git("rev-parse", "HEAD").decode().strip()
    parents = git("rev-list", "--all", "--parents").decode().splitlines()
    if parents != [commit]:
        raise SystemExit("Release repository must have exactly one reachable root commit")
    refs = git("for-each-ref", "--format=%(refname) %(objectname)").decode().splitlines()
    allowed_refs = {"refs/heads/main", "refs/remotes/origin/main", "refs/remotes/origin/HEAD"}
    for ref in refs:
        name, oid = ref.split()
        valid_tag = name == "refs/tags/v1.0.0" and git("rev-parse", name + "^{}").decode().strip() == commit
        if not valid_tag and (name not in allowed_refs or oid != commit):
            raise SystemExit("Unexpected ref in release repository")
        scan("Git ref names", ref.encode(), rules)
    files = tree_files(commit)
    listed = git("rev-list", "--objects", "--all").decode().splitlines()
    reachable = {line.split(" ", 1)[0] for line in listed}
    objects = git("cat-file", "--batch-all-objects", "--batch-check=%(objectname) %(objecttype)").decode().splitlines()
    if {line.split()[0] for line in objects} != reachable:
        raise SystemExit("Release repository contains unreachable Git objects")
    for line in objects:
        oid, object_type = line.split()
        if object_type in ("commit", "tag", "tree"):
            scan(f"Git {object_type} {oid}", git("cat-file", object_type, oid), rules)
    for name, data in files.items():
        if name.endswith(".png"):
            verify_png(data)
        else:
            data.decode("utf-8")
        scan(name, data, rules)
    output.mkdir(parents=True, exist_ok=True)
    archive = output / "volunteer-attendance-1.0.0.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as zipped:
        zipped.comment = commit.encode("ascii")
        for name, data in sorted(files.items()):
            member = zipfile.ZipInfo(PREFIX + name)
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            zipped.writestr(member, data)
    with zipfile.ZipFile(archive) as zipped:
        contents = {info.filename: zipped.read(info) for info in zipped.infolist() if not info.is_dir()}
        if contents != {PREFIX + path: data for path, data in files.items()}:
            raise SystemExit("Archive differs from pinned tree")
        scan("ZIP metadata", zipped.comment, rules)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (output / "MANIFEST.sha256").write_text("".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(files.items())), encoding="utf-8")
    (output / (archive.name + ".sha256")).write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    evidence = {"commit": commit, "tree": git("rev-parse", "HEAD^{tree}").decode().strip(),
                "files": len(files), "objects": len(objects), "archive_sha256": digest,
                "rules": list(rules), "findings": 0, "result": "PASS"}
    (output / "source-audit.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(evidence))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--private-literals-file", type=Path)
    args = parser.parse_args()
    bundle(args.output, args.private_literals_file)
