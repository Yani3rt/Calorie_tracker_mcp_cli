#!/usr/bin/env python3
"""No-follow validation and descriptor-pinned removal for Fedora scripts."""

from __future__ import annotations

import argparse
import errno
import os
import stat
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)


class UnsafeManagedPathError(Exception):
    """Raised when a managed path is unsafe or changes while pinned."""


@dataclass(frozen=True, slots=True)
class RemovalResult:
    managed_path: Path
    existed: bool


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
                _remove_tree_contents(managed_fd)
            else:
                _reject_symlink_entry(managed_fd, "venv")
                _remove_entry(managed_fd, "venv")
            _verify_pinned_binding(data_root, root_fd, managed_fd)
        finally:
            os.close(managed_fd)
        if delete_data:
            os.rmdir("calorie-tracker", dir_fd=root_fd)
            os.fsync(root_fd)
    finally:
        os.close(root_fd)
    return RemovalResult(logical, True)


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
    parser.add_argument("command", choices=("prepare", "verify", "remove"))
    parser.add_argument("data_root", type=Path)
    parser.add_argument("--delete-data", action="store_true")
    return parser


def main() -> int:
    arguments = _parser().parse_args()
    try:
        if arguments.command == "prepare":
            path = prepare_managed(arguments.data_root)
            print(path)
        elif arguments.command == "verify":
            path = verify_managed(arguments.data_root)
            print(path)
        else:
            result = remove_managed(
                arguments.data_root,
                delete_data=arguments.delete_data,
            )
            print("removed" if result.existed else "absent")
            print(result.managed_path)
    except (UnsafeManagedPathError, OSError) as error:
        print(f"Error: {error}.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
