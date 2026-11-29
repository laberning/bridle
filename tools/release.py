#!/usr/bin/env python3
"""Build the release artefacts of the Bridle specification into a directory (default dist/).

Writes, byte-reproducibly (nothing in them depends on the commit, the clock, the machine or the
zlib version):

    bridle-cpp-<version>.zip                       BRIDLE_VERSION, bridle_protocol.h, bridle_vectors.h,
                                                   bridle_scenarios.h: what a firmware or host
                                                   codec compiles against
    bridle_protocol-<version>-py3-none-any.whl     the Python package (codec, session tools, runner)
    SHA256SUMS                                     the sum of both, in `sha256sum` format

The release job of a tag builds the same files and fails unless SHA256SUMS equals the one committed
in release/, so the files on GitHub are the files the consumers pinned.

<version> is the release version of pyproject.toml (major.minor.patch).

Usage: release.py [OUTDIR]          (SOURCE_DATE_EPOCH must be set; the Makefile sets it)
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import time
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

from bridle import bridle, cpp_gen  # noqa: E402
from bridle._data import data_path  # noqa: E402


def release_version() -> str:
    """The release version, major.minor.patch, as pyproject.toml writes it."""
    return tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


def unset_bounds() -> list[str]:
    """What the .ksy still leaves open that a release must state: each profile whose `get_rssi` reply bound
    (`-get-rssi-reply-us`, SPECIFICATION.md §4) is `pending`. A release names a bound a port was measured against, so it is
    never built while one is missing."""
    return [f"phy_profile {entry['id']}: -get-rssi-reply-us is '{bridle.RSSI_REPLY_PENDING}'"
            for entry in bridle._enum_entries("phy_profile").values() if bridle.rssi_reply_bound_us(entry) is None]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_zip(path: Path, entries: dict[str, bytes], epoch: int) -> None:
    """Sorted entries, fixed timestamp and permissions, stored uncompressed (deflate output differs
    between zlib builds, and the headers are small)."""
    stamp = time.gmtime(epoch)[:6]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
        for name in sorted(entries):
            info = zipfile.ZipInfo(name, stamp)
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = 0o644 << 16
            info.create_system = 3
            archive.writestr(info, entries[name])


def cpp_zip(out: Path, epoch: int) -> Path:
    headers = {
        "bridle_protocol.h": cpp_gen.protocol_header(),
        "bridle_vectors.h": cpp_gen.vectors_header(data_path("vectors.yaml")),
        "bridle_scenarios.h": cpp_gen.scenarios_header(data_path("scenarios.yaml")),
    }
    entries = {name: text.encode() for name, text in headers.items()}
    version = release_version()
    lines = [f"tag=bridle-v{version}", f"protocol={bridle.PROTO_VERSION}"]
    lines += [f"{name} sha256={sha256(data)}" for name, data in sorted(entries.items())]
    entries["BRIDLE_VERSION"] = ("\n".join(lines) + "\n").encode()
    path = out / f"bridle-cpp-{version}.zip"
    write_zip(path, entries, epoch)
    return path


def wheel(out: Path, epoch: int) -> Path:
    """Build with the pinned backend, then restore the archive with stored entries and a fixed stamp."""
    with tempfile.TemporaryDirectory() as tmp:
        build = subprocess.run([sys.executable, "-m", "hatchling", "build", "-t", "wheel", "-d", tmp], cwd=ROOT,
                               env={**os.environ, "SOURCE_DATE_EPOCH": str(epoch)}, capture_output=True, text=True)
        if build.returncode:
            sys.exit(f"release.py: hatchling failed\n{build.stdout}{build.stderr}")
        built = next(Path(tmp).glob("*.whl"))
        with zipfile.ZipFile(built) as archive:
            entries = {info.filename: archive.read(info) for info in archive.infolist()}
        path = out / built.name
        write_zip(path, entries, epoch)
    return path


def main(argv: list[str]) -> int:
    if "SOURCE_DATE_EPOCH" not in os.environ:
        print("release.py: SOURCE_DATE_EPOCH is not set", file=sys.stderr)
        return 2
    open_items = unset_bounds()
    if open_items:
        print("release.py: not a release yet, the specification still has placeholders:\n  " + "\n  ".join(open_items),
              file=sys.stderr)
        return 2
    epoch = int(os.environ["SOURCE_DATE_EPOCH"])
    out = Path(argv[1]) if len(argv) > 1 else ROOT / "dist"
    out.mkdir(parents=True, exist_ok=True)
    for pattern in ("bridle-cpp-*.zip", "bridle_protocol-*.whl", "SHA256SUMS"):
        for old in out.glob(pattern):
            old.unlink()
    files = [cpp_zip(out, epoch), wheel(out, epoch)]
    sums = "".join(f"{sha256(f.read_bytes())}  {f.name}\n" for f in sorted(files, key=lambda f: f.name))
    (out / "SHA256SUMS").write_text(sums)
    print(sums, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
