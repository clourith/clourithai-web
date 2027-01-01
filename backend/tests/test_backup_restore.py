from __future__ import annotations
import importlib.util
import io
import tarfile
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[2] / "ops" / "validate_archive.py"
SPEC = importlib.util.spec_from_file_location("clourith_validate_archive", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

def _archive(path: Path, entry: tarfile.TarInfo, payload: bytes = b"safe") -> None:
    with tarfile.open(path, "w:gz") as archive:
        archive.addfile(entry, io.BytesIO(payload) if entry.isfile() else None)

def test_backup_archive_accepts_regular_file_and_directory(tmp_path):
    path = tmp_path / "valid.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        directory = tarfile.TarInfo("documents")
        directory.type = tarfile.DIRTYPE
        archive.addfile(directory)
        file_entry = tarfile.TarInfo("documents/readme.txt")
        file_entry.size = 4
        archive.addfile(file_entry, io.BytesIO(b"safe"))
    MODULE.validate_archive(str(path))

def test_backup_archive_rejects_parent_traversal(tmp_path):
    path = tmp_path / "traversal.tar.gz"
    entry = tarfile.TarInfo("../outside.txt")
    entry.size = 4
    _archive(path, entry)
    try:
        MODULE.validate_archive(str(path))
    except ValueError as exc:
        assert "unsafe archive path" in str(exc)
    else:
        raise AssertionError("parent traversal archive was accepted")

def test_backup_archive_rejects_absolute_path(tmp_path):
    path = tmp_path / "absolute.tar.gz"
    entry = tarfile.TarInfo("/outside.txt")
    entry.size = 4
    _archive(path, entry)
    try:
        MODULE.validate_archive(str(path))
    except ValueError as exc:
        assert "unsafe archive path" in str(exc)
    else:
        raise AssertionError("absolute archive path was accepted")

def test_backup_archive_rejects_symlink(tmp_path):
    path = tmp_path / "symlink.tar.gz"
    entry = tarfile.TarInfo("link")
    entry.type = tarfile.SYMTYPE
    entry.linkname = "../../outside"
    _archive(path, entry)
    try:
        MODULE.validate_archive(str(path))
    except ValueError as exc:
        assert "unsupported archive entry type" in str(exc)
    else:
        raise AssertionError("symlink archive entry was accepted")

def test_backup_archive_rejects_hardlink(tmp_path):
    path = tmp_path / "hardlink.tar.gz"
    entry = tarfile.TarInfo("link")
    entry.type = tarfile.LNKTYPE
    entry.linkname = "target"
    _archive(path, entry)
    try:
        MODULE.validate_archive(str(path))
    except ValueError as exc:
        assert "unsupported archive entry type" in str(exc)
    else:
        raise AssertionError("hardlink archive entry was accepted")
