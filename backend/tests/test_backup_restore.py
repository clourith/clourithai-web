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


def test_backup_archive_enforces_uncompressed_size_limit(tmp_path, monkeypatch):
    path = tmp_path / "oversized.tar.gz"
    entry = tarfile.TarInfo("large.bin")
    entry.size = 4
    _archive(path, entry)
    monkeypatch.setattr(MODULE, "MAX_UNCOMPRESSED_BYTES", 3)
    try:
        MODULE.validate_archive(str(path))
    except ValueError as exc:
        assert "uncompressed size limit" in str(exc)
    else:
        raise AssertionError("oversized archive was accepted")


def test_backup_archive_enforces_member_count_limit(tmp_path, monkeypatch):
    path = tmp_path / "many.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for name in ("one.txt", "two.txt"):
            entry = tarfile.TarInfo(name)
            entry.size = 1
            archive.addfile(entry, io.BytesIO(b"x"))
    monkeypatch.setattr(MODULE, "MAX_MEMBERS", 1)
    try:
        MODULE.validate_archive(str(path))
    except ValueError as exc:
        assert "too many entries" in str(exc)
    else:
        raise AssertionError("archive with too many entries was accepted")


def test_backup_script_requires_writers_to_be_quiesced(tmp_path):
    import os
    import subprocess

    script = Path(__file__).resolve().parents[2] / "ops" / "backup.sh"
    env = os.environ.copy()
    env.update({
        "DB_CONTAINER": "not-used",
        "DB_USER": "test",
        "DB_NAME": "test",
        "FILES_PATH": str(tmp_path),
        "BACKUP_DIR": str(tmp_path / "backups"),
    })
    env.pop("BACKUP_QUIESCED", None)
    result = subprocess.run(
        ["bash", str(script)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "Stop all application/worker writers" in result.stderr
    assert not (tmp_path / "backups").exists()


def test_restore_preflights_archive_and_database_dump_before_mutation():
    script = Path(__file__).resolve().parents[2] / "ops" / "restore.sh"
    source = script.read_text(encoding="utf-8")
    archive_check = source.index('python3 "$SCRIPT_DIR/validate_archive.py"')
    dump_check = source.index('pg_restore --list')
    destructive_restore = source.index('pg_restore -U "$DB_USER" -d "$DB_NAME" --clean')
    extraction = source.index('tar -xzf "$WORK_DIR/files.tar.gz"')
    assert archive_check < dump_check < destructive_restore < extraction


def test_backup_publishes_only_after_checksums_are_written():
    script = Path(__file__).resolve().parents[2] / "ops" / "backup.sh"
    source = script.read_text(encoding="utf-8")
    checksums = source.index("sha256sum -- * > SHA256SUMS")
    publish = source.index('mv "$OUT_DIR" "$FINAL_DIR"')
    assert checksums < publish
    assert 'BACKUP_QUIESCED:-' in source
    assert 'mktemp -d "$BACKUP_DIR/.${STAMP}.partial.XXXXXX"' in source


def test_backup_archive_rejects_duplicate_paths(tmp_path):
    path = tmp_path / "duplicate.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for _ in range(2):
            entry = tarfile.TarInfo("same.txt")
            entry.size = 1
            archive.addfile(entry, io.BytesIO(b"x"))
    try:
        MODULE.validate_archive(str(path))
    except ValueError as exc:
        assert "duplicate archive path" in str(exc)
    else:
        raise AssertionError("duplicate archive path was accepted")


def test_backup_archive_rejects_file_as_parent(tmp_path):
    path = tmp_path / "file-parent.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        parent = tarfile.TarInfo("parent")
        parent.size = 1
        archive.addfile(parent, io.BytesIO(b"x"))
        child = tarfile.TarInfo("parent/child.txt")
        child.size = 1
        archive.addfile(child, io.BytesIO(b"x"))
    try:
        MODULE.validate_archive(str(path))
    except ValueError as exc:
        assert "file used as directory" in str(exc)
    else:
        raise AssertionError("file-as-parent archive was accepted")
