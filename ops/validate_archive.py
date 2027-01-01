#!/usr/bin/env python3
"""Validate a ClourithAI file backup tarball before extraction."""
from __future__ import annotations
import sys
import tarfile
from pathlib import PurePosixPath

MAX_MEMBERS = 100_000
MAX_UNCOMPRESSED_BYTES = 100 * (1 << 30)

def validate_archive(path: str) -> None:
    members = 0
    total_size = 0
    with tarfile.open(path, mode="r|gz") as archive:
        for member in archive:
            members += 1
            if members > MAX_MEMBERS:
                raise ValueError("archive contains too many entries")
            name = member.name
            pure = PurePosixPath(name)
            if not name or pure.is_absolute() or any(part in ("", ".", "..") for part in pure.parts):
                raise ValueError(f"unsafe archive path: {name!r}")
            if not (member.isdir() or member.isfile()):
                raise ValueError(f"unsupported archive entry type: {name!r}")
            if member.isfile():
                if member.size < 0:
                    raise ValueError(f"invalid file size: {name!r}")
                total_size += member.size
                if total_size > MAX_UNCOMPRESSED_BYTES:
                    raise ValueError("archive exceeds uncompressed size limit")

if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: validate_archive.py FILES_ARCHIVE.tar.gz", file=sys.stderr)
        raise SystemExit(2)
    try:
        validate_archive(sys.argv[1])
    except (OSError, tarfile.TarError, ValueError) as exc:
        print(f"Unsafe or invalid backup archive: {exc}", file=sys.stderr)
        raise SystemExit(2)
