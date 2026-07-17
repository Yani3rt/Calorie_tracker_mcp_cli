import errno
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from calorie_tracker.domain.errors import StorageError, ValidationError


@dataclass(frozen=True, slots=True)
class SecureParent:
    absolute_path: Path
    descriptor: int
    leaf_name: str


def absolute_path(path: Path) -> Path:
    """Make a path absolute without following any symbolic links."""
    return Path(os.path.abspath(os.fspath(path.expanduser())))


@contextmanager
def secure_parent(path: Path, *, operation: str) -> Iterator[SecureParent]:
    """Open/create a path's parent hierarchy without following symbolic links."""
    destination = absolute_path(path)
    if destination == Path(destination.anchor) or not destination.name:
        raise ValidationError(f"{operation} output path is invalid.")

    directory_flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    current_descriptor: int | None = None
    try:
        current_descriptor = os.open(destination.anchor, directory_flags)
        for component in destination.parts[1:-1]:
            created = False
            try:
                child_descriptor = os.open(component, directory_flags, dir_fd=current_descriptor)
            except FileNotFoundError:
                try:
                    os.mkdir(component, mode=0o700, dir_fd=current_descriptor)
                    created = True
                except FileExistsError:
                    pass
                try:
                    child_descriptor = os.open(
                        component, directory_flags, dir_fd=current_descriptor
                    )
                except OSError as error:
                    _raise_component_error(error, operation)
            except OSError as error:
                _raise_component_error(error, operation)

            if created:
                os.fchmod(child_descriptor, 0o700)
            os.close(current_descriptor)
            current_descriptor = child_descriptor

        try:
            leaf_status = os.stat(
                destination.name,
                dir_fd=current_descriptor,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            leaf_status = None
        if leaf_status is not None and stat.S_ISLNK(leaf_status.st_mode):
            raise ValidationError(f"{operation} output path must not contain symbolic links.")

        yield SecureParent(destination, current_descriptor, destination.name)
    except ValidationError:
        raise
    except OSError as error:
        raise StorageError() from error
    finally:
        if current_descriptor is not None:
            os.close(current_descriptor)


def _raise_component_error(error: OSError, operation: str) -> None:
    if error.errno in {errno.ELOOP, errno.ENOTDIR}:
        raise ValidationError(f"{operation} output path must not contain symbolic links.") from None
    raise StorageError() from error
