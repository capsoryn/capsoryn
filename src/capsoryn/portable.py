"""Export and import `.capsule` files (capsule-spec §9).

A `.capsule` is a zstd-compressed tar holding `EXPORT.json` and the capsule directory
under `capsule/`. EXPORT.json lists the sha256 of every file; importers verify all of
them. Export refuses if anything in the capsule, including git history, looks like a
credential.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import socket
import tarfile
import tempfile
from pathlib import Path

import zstandard

from . import SPEC_VERSION
from .canonical import canonical_json, now, sha256_hex
from .capsule import Capsule, CapsuleError, _migrate_legacy, capsules_dir, git, git_dir, secure_git_dir

SKIP = {".lock", ".pause"}
KEY_ENV_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
SECRET_PATTERNS = [
    ("anthropic key", re.compile(rb"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("openai-style key", re.compile(rb"sk-(?:proj-)?[A-Za-z0-9_\-]{20,}")),
    ("google api key", re.compile(rb"AIza[0-9A-Za-z_\-]{30,}")),
    ("github token", re.compile(rb"gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}")),
    ("aws access key", re.compile(rb"AKIA[0-9A-Z]{16}")),
    ("private key block", re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH |)PRIVATE KEY-----")),
    ("evm private key", re.compile(rb"(?i)priv(?:ate)?[_ -]?key\W{0,6}(?:0x)?[0-9a-f]{64}")),
]


class ExportRefused(CapsuleError):
    pass


def host_id() -> str:
    """A stable, non-identifying label for this machine."""
    return sha256_hex(socket.gethostname())[:12]


def _files(root: Path) -> list[Path]:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for f in sorted(filenames):
            p = Path(dirpath) / f
            if p.relative_to(root).as_posix() not in SKIP and not p.is_symlink():
                out.append(p)
    return out


def _env_secrets() -> list[bytes]:
    return [
        v.encode() for k, v in os.environ.items()
        if v and len(v) >= 12 and any(h in k.upper() for h in KEY_ENV_HINTS)
    ]  # fmt: skip


def scan_secrets(cap: Capsule) -> list[str]:
    """Return human-readable findings; empty means clean."""
    env = _env_secrets()
    findings: list[str] = []

    def check(label: str, data: bytes) -> None:
        for name, pat in SECRET_PATTERNS:
            if pat.search(data):
                findings.append(f"{label}: looks like a {name}")
        for v in env:
            if v in data:
                findings.append(f"{label}: contains the value of a secret environment variable")
                break

    gd = git_dir(cap.workspace)
    for p in _files(cap.root):
        if gd in p.parents:
            continue  # git objects are compressed; scanned below via git itself
        check(p.relative_to(cap.root).as_posix(), p.read_bytes())
    # Every object in the workspace history, decompressed.
    r = git(cap.workspace, "cat-file", "--batch-all-objects", "--batch", binary=True)
    buf = r.stdout
    i = 0
    while i < len(buf):
        nl = buf.index(b"\n", i)
        parts = buf[i:nl].split()
        if len(parts) != 3:  # "<sha> missing"
            i = nl + 1
            continue
        sha, typ, size = parts
        body = buf[nl + 1 : nl + 1 + int(size)]
        if typ == b"blob":
            check(f"workspace git object {sha.decode()[:12]}", body)
        i = nl + 1 + int(size) + 1
    return findings


def export(cap: Capsule, out: Path) -> dict:
    with cap.lock():
        problems = cap.validate()
        if problems:
            raise CapsuleError("capsule is not valid; fix before export:\n" + "\n".join(problems))
        findings = scan_secrets(cap)
        if findings:
            raise ExportRefused("export refused, possible secrets found:\n  " + "\n  ".join(findings))
        files = _files(cap.root)
        m = cap.manifest
        meta = {
            "spec_version": SPEC_VERSION,
            "capsule_id": m["capsule_id"],
            "name": m["name"],
            "exported_at": now(),
            "export_host": host_id(),
            "files": {p.relative_to(cap.root).as_posix(): sha256_hex(p.read_bytes()) for p in files},
        }
        tmp = out.with_name(out.name + ".part")
        with open(tmp, "wb") as fh:
            with zstandard.ZstdCompressor(level=10).stream_writer(fh) as zw:
                with tarfile.open(fileobj=zw, mode="w|", format=tarfile.PAX_FORMAT) as tar:
                    data = (json.dumps(meta, indent=2) + "\n").encode()
                    info = tarfile.TarInfo("EXPORT.json")
                    info.size, info.mtime, info.mode = len(data), 0, 0o644
                    tar.addfile(info, io.BytesIO(data))
                    for p in files:
                        rel = p.relative_to(cap.root).as_posix()
                        ti = tar.gettarinfo(str(p), arcname=f"capsule/{rel}")
                        ti.uid = ti.gid = 0
                        ti.uname = ti.gname = ""
                        ti.mtime = 0
                        with open(p, "rb") as f:
                            tar.addfile(ti, f)
        os.replace(tmp, out)
        return meta


def _read_archive(path: Path, dest: Path) -> dict:
    with open(path, "rb") as fh:
        try:
            with zstandard.ZstdDecompressor().stream_reader(fh) as zr:
                with tarfile.open(fileobj=zr, mode="r|") as tar:
                    tar.extractall(dest, filter="data")
        except (zstandard.ZstdError, tarfile.TarError, OSError) as e:
            raise CapsuleError(f"not a readable .capsule file: {e}") from e
    meta_path = dest / "EXPORT.json"
    if not meta_path.exists():
        raise CapsuleError("not a .capsule file (no EXPORT.json)")
    return json.loads(meta_path.read_text(encoding="utf-8"))


def _check_version(meta: dict) -> None:
    theirs = str(meta.get("spec_version", ""))
    if theirs.split(".")[0] != SPEC_VERSION.split(".")[0]:
        raise CapsuleError(
            f"capsule uses spec {theirs!r}; this runtime supports {SPEC_VERSION} "
            f"(major {SPEC_VERSION.split('.')[0]})"
        )


def inspect(path: Path) -> dict:
    with tempfile.TemporaryDirectory() as d:
        meta = _read_archive(path, Path(d))
        manifest_p = Path(d) / "capsule" / "manifest.json"
        manifest = json.loads(manifest_p.read_text()) if manifest_p.exists() else None
    return {"export": {k: v for k, v in meta.items() if k != "files"},
            "files": len(meta.get("files", {})), "manifest": manifest}


def import_(path: Path, name: str | None = None) -> Capsule:
    capsules_dir().mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=capsules_dir(), prefix=".import-") as d:
        meta = _read_archive(path, Path(d))
        _check_version(meta)
        root = Path(d) / "capsule"
        listed = meta.get("files", {})
        present = {p.relative_to(root).as_posix() for p in _files(root)} if root.exists() else set()
        if present != set(listed):
            extra, missing = present - set(listed), set(listed) - present
            raise CapsuleError(f"archive contents differ from EXPORT.json "
                               f"(extra: {sorted(extra)[:3]}, missing: {sorted(missing)[:3]})")
        for rel, digest in listed.items():
            if sha256_hex((root / rel).read_bytes()) != digest:
                raise CapsuleError(f"integrity check failed for {rel}")
        # The repository came from elsewhere: never trust its config or hooks.
        _migrate_legacy(root / "workspace")
        if git_dir(root / "workspace").is_dir():
            secure_git_dir(git_dir(root / "workspace"))
        cap = Capsule(root)
        problems = cap.validate()
        if problems:
            raise CapsuleError("imported capsule is not valid:\n" + "\n".join(problems))
        target_name = name or cap.manifest["name"]
        target = capsules_dir() / target_name
        if target.exists():
            raise CapsuleError(f"a capsule named {target_name!r} already exists; use --as NEW_NAME")
        if name:
            cap.update_manifest(name=name)
        cap.events.append("migrate", {
            "from_host": meta.get("export_host"), "to_host": host_id(),
            "export_sha256": sha256_hex(canonical_json(listed)),
        })  # fmt: skip
        shutil.move(str(root), str(target))
    return Capsule(target)
