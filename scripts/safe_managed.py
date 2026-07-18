#!/usr/bin/env python3
"""No-follow validation and descriptor-pinned removal for Fedora scripts."""

from __future__ import annotations

import argparse
import errno
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)


class UnsafeManagedPathError(Exception):
    """Raised when a managed path is unsafe or changes while pinned."""


@dataclass(frozen=True, slots=True)
class RemovalResult:
    managed_path: Path
    existed: bool


@dataclass(frozen=True, slots=True)
class InstallResult:
    managed_path: Path
    cli_path: Path
    mcp_path: Path


def install_managed(
    data_root: Path,
    wheel_path: Path,
    *,
    python_command: Path,
) -> InstallResult:
    logical_managed = _logical_managed_path(data_root)
    logical_venv = logical_managed / "venv"
    root_fd = _open_absolute_directory(data_root, create=True)
    try:
        managed_fd = _open_child_directory(root_fd, "calorie-tracker", create=True)
        try:
            _verify_containment(data_root, root_fd, managed_fd)
            _reject_symlink_entry(managed_fd, "venv")
            os.fchmod(managed_fd, 0o700)
            with tempfile.TemporaryDirectory(prefix="calorie-tracker-install-") as temporary:
                staged_venv = (Path(temporary) / "venv").resolve(strict=False)
                subprocess.run(
                    [str(python_command), "-m", "venv", str(staged_venv)],
                    check=True,
                )
                staged_pip = staged_venv / "bin" / "pip"
                subprocess.run([str(staged_pip), "install", str(wheel_path)], check=True)
                _require_staged_executables(staged_venv)
                _rewrite_staged_paths(staged_venv, logical_venv)
                _publish_staged_venv(
                    staged_venv,
                    data_root,
                    root_fd,
                    managed_fd,
                )
        finally:
            os.close(managed_fd)
    finally:
        os.close(root_fd)
    return InstallResult(
        managed_path=logical_managed,
        cli_path=logical_venv / "bin" / "calorie-tracker",
        mcp_path=logical_venv / "bin" / "calorie-tracker-mcp",
    )


def prepare_managed(data_root: Path) -> Path:
    root_fd = _open_absolute_directory(data_root, create=True)
    try:
        managed_fd = _open_child_directory(root_fd, "calorie-tracker", create=True)
        try:
            _verify_containment(data_root, root_fd, managed_fd)
            _reject_symlink_entry(managed_fd, "venv")
            os.fchmod(managed_fd, 0o700)
        finally:
            os.close(managed_fd)
    finally:
        os.close(root_fd)
    return _logical_managed_path(data_root)


def verify_managed(data_root: Path) -> Path:
    root_fd = _open_absolute_directory(data_root, create=False)
    try:
        managed_fd = _open_child_directory(root_fd, "calorie-tracker", create=False)
        try:
            _verify_containment(data_root, root_fd, managed_fd)
            _reject_symlink_entry(managed_fd, "venv")
        finally:
            os.close(managed_fd)
    finally:
        os.close(root_fd)
    return _logical_managed_path(data_root)


def remove_managed(data_root: Path, *, delete_data: bool) -> RemovalResult:
    logical = _logical_managed_path(data_root)
    quarantine_name: str | None = None
    quarantined_identity: tuple[int, int] | None = None
    try:
        root_fd = _open_absolute_directory(data_root, create=False)
    except FileNotFoundError:
        return RemovalResult(logical, False)
    try:
        try:
            managed_fd = _open_child_directory(root_fd, "calorie-tracker", create=False)
        except FileNotFoundError:
            return RemovalResult(logical, False)
        try:
            _verify_containment(data_root, root_fd, managed_fd)
            if delete_data:
                quarantine_name, quarantined_identity = _quarantine_managed(
                    data_root,
                    root_fd,
                    managed_fd,
                )
                try:
                    _remove_tree_contents(managed_fd)
                except OSError:
                    raise UnsafeManagedPathError(
                        "managed path changed during the operation"
                    ) from None
            else:
                _reject_symlink_entry(managed_fd, "venv")
                _remove_entry(managed_fd, "venv")
                _verify_pinned_binding(data_root, root_fd, managed_fd)
        finally:
            os.close(managed_fd)
        if delete_data:
            assert quarantine_name is not None
            assert quarantined_identity is not None
            _require_entry_identity(root_fd, quarantine_name, quarantined_identity)
            os.rmdir(quarantine_name, dir_fd=root_fd)
            os.fsync(root_fd)
    finally:
        os.close(root_fd)
    return RemovalResult(logical, True)


def _publish_staged_venv(
    staged_venv: Path,
    data_root: Path,
    root_fd: int,
    managed_fd: int,
) -> None:
    candidate_name = f".venv-install-{uuid4().hex}"
    old_name: str | None = None
    published_identity: tuple[int, int] | None = None
    _copy_tree_to_directory(staged_venv, managed_fd, candidate_name)
    try:
        candidate_status = os.stat(
            candidate_name,
            dir_fd=managed_fd,
            follow_symlinks=False,
        )
        published_identity = (candidate_status.st_dev, candidate_status.st_ino)
        _verify_pinned_binding(data_root, root_fd, managed_fd)
        if _entry_exists(managed_fd, "venv"):
            _reject_symlink_entry(managed_fd, "venv")
            old_name = f".venv-old-{uuid4().hex}"
            os.rename("venv", old_name, src_dir_fd=managed_fd, dst_dir_fd=managed_fd)
        os.rename(candidate_name, "venv", src_dir_fd=managed_fd, dst_dir_fd=managed_fd)
        candidate_name = ""
        _verify_pinned_binding(data_root, root_fd, managed_fd)
        _require_entry_identity(managed_fd, "venv", published_identity)
        if old_name is not None:
            _remove_entry(managed_fd, old_name)
        os.fsync(managed_fd)
    except BaseException:
        if published_identity is not None:
            _remove_entry_if_identity(managed_fd, "venv", published_identity)
        if old_name is not None and not _entry_exists(managed_fd, "venv"):
            with suppress(OSError):
                os.rename(old_name, "venv", src_dir_fd=managed_fd, dst_dir_fd=managed_fd)
        raise
    finally:
        if candidate_name:
            with suppress(OSError):
                _remove_entry(managed_fd, candidate_name)


def _require_staged_executables(staged_venv: Path) -> None:
    for name in ("calorie-tracker", "calorie-tracker-mcp"):
        executable = staged_venv / "bin" / name
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise UnsafeManagedPathError("installation did not create both expected executables")


def _rewrite_staged_paths(staged_venv: Path, logical_venv: Path) -> None:
    sources = sorted(
        {os.fsencode(staged_venv), os.fsencode(staged_venv.resolve())},
        key=len,
        reverse=True,
    )
    replacement = os.fsencode(logical_venv)
    for path in (staged_venv / "bin").iterdir():
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        rewritten = data
        for source in sources:
            rewritten = rewritten.replace(source, replacement)
        if rewritten != data:
            path.write_bytes(rewritten)


def _copy_tree_to_directory(source: Path, parent_fd: int, name: str) -> None:
    source_status = source.stat(follow_symlinks=False)
    os.mkdir(name, stat.S_IMODE(source_status.st_mode), dir_fd=parent_fd)
    destination_fd = _open_child_directory(parent_fd, name, create=False)
    try:
        for entry in os.scandir(source):
            entry_source = source / entry.name
            if entry.is_symlink():
                os.symlink(os.readlink(entry_source), entry.name, dir_fd=destination_fd)
            elif entry.is_dir(follow_symlinks=False):
                _copy_tree_to_directory(entry_source, destination_fd, entry.name)
            elif entry.is_file(follow_symlinks=False):
                _copy_regular_file(entry_source, destination_fd, entry.name)
            else:
                raise UnsafeManagedPathError("staged environment contains an unsupported file")
        os.fsync(destination_fd)
    finally:
        os.close(destination_fd)


def _copy_regular_file(source: Path, parent_fd: int, name: str) -> None:
    source_fd = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    destination_fd: int | None = None
    try:
        source_status = os.fstat(source_fd)
        destination_fd = os.open(
            name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            stat.S_IMODE(source_status.st_mode),
            dir_fd=parent_fd,
        )
        with (
            os.fdopen(source_fd, "rb", closefd=False) as source_file,
            os.fdopen(destination_fd, "wb", closefd=False) as destination_file,
        ):
            shutil.copyfileobj(source_file, destination_file)
            destination_file.flush()
        os.fchmod(destination_fd, stat.S_IMODE(source_status.st_mode))
        os.fsync(destination_fd)
    finally:
        os.close(source_fd)
        if destination_fd is not None:
            os.close(destination_fd)


def _quarantine_managed(
    data_root: Path,
    root_fd: int,
    managed_fd: int,
) -> tuple[str, tuple[int, int]]:
    _verify_pinned_binding(data_root, root_fd, managed_fd)
    quarantine_name = f".calorie-tracker-delete-{uuid4().hex}"
    os.rename(
        "calorie-tracker",
        quarantine_name,
        src_dir_fd=root_fd,
        dst_dir_fd=root_fd,
    )
    managed_status = os.fstat(managed_fd)
    expected_identity = (managed_status.st_dev, managed_status.st_ino)
    try:
        _require_entry_identity(root_fd, quarantine_name, expected_identity)
    except BaseException:
        if not _entry_exists(root_fd, "calorie-tracker"):
            with suppress(OSError):
                os.rename(
                    quarantine_name,
                    "calorie-tracker",
                    src_dir_fd=root_fd,
                    dst_dir_fd=root_fd,
                )
        raise UnsafeManagedPathError("managed path changed during the operation") from None
    return quarantine_name, expected_identity


def _entry_exists(parent_fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _require_entry_identity(
    parent_fd: int,
    name: str,
    expected_identity: tuple[int, int],
) -> None:
    status = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    if (status.st_dev, status.st_ino) != expected_identity:
        raise UnsafeManagedPathError("managed path changed during the operation")


def _remove_entry_if_identity(
    parent_fd: int,
    name: str,
    expected_identity: tuple[int, int],
) -> None:
    try:
        _require_entry_identity(parent_fd, name, expected_identity)
    except (FileNotFoundError, UnsafeManagedPathError):
        return
    _remove_entry(parent_fd, name)


def _logical_managed_path(data_root: Path) -> Path:
    if not data_root.is_absolute() or ".." in data_root.parts:
        raise UnsafeManagedPathError("data root must be an absolute path without '..'")
    return data_root / "calorie-tracker"


def _open_absolute_directory(path: Path, *, create: bool) -> int:
    _logical_managed_path(path)
    descriptor = os.open(path.anchor, _DIRECTORY_FLAGS)
    try:
        for component in path.parts[1:]:
            next_descriptor = _open_child_directory(descriptor, component, create=create)
            os.close(descriptor)
            descriptor = next_descriptor
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _open_child_directory(parent_fd: int, name: str, *, create: bool) -> int:
    try:
        return os.open(name, _DIRECTORY_FLAGS, dir_fd=parent_fd)
    except FileNotFoundError:
        if not create:
            raise
        with suppress(FileExistsError):
            os.mkdir(name, 0o700, dir_fd=parent_fd)
        descriptor = os.open(name, _DIRECTORY_FLAGS, dir_fd=parent_fd)
        os.fchmod(descriptor, 0o700)
        return descriptor
    except OSError as error:
        if error.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise UnsafeManagedPathError("managed path must not contain symbolic links") from None
        raise


def _reject_symlink_entry(parent_fd: int, name: str) -> None:
    try:
        status = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(status.st_mode):
        raise UnsafeManagedPathError("managed path must not contain symbolic links")


def _verify_containment(data_root: Path, root_fd: int, managed_fd: int) -> None:
    canonical_root = Path(os.path.realpath(data_root))
    canonical_managed = canonical_root / "calorie-tracker"
    if os.path.commonpath((canonical_root, canonical_managed)) != str(canonical_root):
        raise UnsafeManagedPathError("managed root is outside the canonical XDG root")
    _verify_pinned_binding(data_root, root_fd, managed_fd)


def _verify_pinned_binding(data_root: Path, root_fd: int, managed_fd: int) -> None:
    root_path_status = os.stat(data_root, follow_symlinks=False)
    root_fd_status = os.fstat(root_fd)
    managed_path_status = os.stat("calorie-tracker", dir_fd=root_fd, follow_symlinks=False)
    managed_fd_status = os.fstat(managed_fd)
    if (
        not stat.S_ISDIR(root_path_status.st_mode)
        or (root_path_status.st_dev, root_path_status.st_ino)
        != (root_fd_status.st_dev, root_fd_status.st_ino)
        or not stat.S_ISDIR(managed_path_status.st_mode)
        or (managed_path_status.st_dev, managed_path_status.st_ino)
        != (managed_fd_status.st_dev, managed_fd_status.st_ino)
    ):
        raise UnsafeManagedPathError("managed path changed during the operation")


def _remove_entry(parent_fd: int, name: str) -> None:
    try:
        status = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(status.st_mode):
        child_fd = _open_child_directory(parent_fd, name, create=False)
        try:
            _remove_tree_contents(child_fd)
        finally:
            os.close(child_fd)
        os.rmdir(name, dir_fd=parent_fd)
    else:
        os.unlink(name, dir_fd=parent_fd)


def _remove_tree_contents(directory_fd: int) -> None:
    for name in os.listdir(directory_fd):
        if name in {".", ".."}:
            continue
        _remove_entry(directory_fd, name)
    os.fsync(directory_fd)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("install", "prepare", "verify", "remove"))
    parser.add_argument("data_root", type=Path)
    parser.add_argument("wheel_path", nargs="?", type=Path)
    parser.add_argument("--python-command", type=Path)
    parser.add_argument("--delete-data", action="store_true")
    return parser


def main() -> int:
    arguments = _parser().parse_args()
    try:
        if arguments.command == "install":
            if arguments.wheel_path is None or arguments.python_command is None:
                raise UnsafeManagedPathError("install requires a wheel path and --python-command")
            install_result = install_managed(
                arguments.data_root,
                arguments.wheel_path,
                python_command=arguments.python_command,
            )
            print(install_result.managed_path)
        elif arguments.command == "prepare":
            path = prepare_managed(arguments.data_root)
            print(path)
        elif arguments.command == "verify":
            path = verify_managed(arguments.data_root)
            print(path)
        else:
            removal_result = remove_managed(
                arguments.data_root,
                delete_data=arguments.delete_data,
            )
            print("removed" if removal_result.existed else "absent")
            print(removal_result.managed_path)
    except subprocess.CalledProcessError as error:
        print(
            f"Error: installation command failed with exit status {error.returncode}.",
            file=sys.stderr,
        )
        return 2
    except (UnsafeManagedPathError, OSError) as error:
        print(f"Error: {error}.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
