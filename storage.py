"""Cross-process atomic JSON/text persistence with file locking (stdlib only)."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import time

if os.name == "nt":
    import msvcrt
else:
    import fcntl


@contextmanager
def locked_file(path: Path, timeout: float = 15.0):
    """Acquire an exclusive cross-process advisory/byte-range lock for `path`."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    deadline = time.monotonic() + timeout
    with open(lock_path, "a+b") as handle:
        # Ensure at least 1 byte exists for Windows byte-range locking.
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        acquired = False
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for lock: {lock_path}")
                time.sleep(0.05)
        try:
            yield
        finally:
            if acquired:
                try:
                    handle.seek(0)
                    if os.name == "nt":
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass


def atomic_write_text(path: Path, value: str) -> None:
    """Write UTF-8 text atomically using a unique temporary file and os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            delete=False,
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
        ) as out:
            out.write(value)
            out.flush()
            os.fsync(out.fileno())
            temp_path = Path(out.name)
        for attempt in range(5):
            try:
                os.replace(temp_path, path)
                temp_path = None
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass


def atomic_write_json(path: Path, value) -> None:
    """Serialize `value` as UTF-8 JSON and write atomically."""
    atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path, default=None):
    """Read UTF-8 JSON if present; return `default` on missing or invalid JSON."""
    path = Path(path)
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return {} if default is None else default


def update_json(path: Path, mutator, *, default=None, timeout: float = 15.0):
    """Perform a cross-process locked read-modify-write on a JSON file."""
    path = Path(path)
    with locked_file(path, timeout=timeout):
        base_default = {} if default is None else default
        data = read_json(path, base_default)
        result = mutator(data)
        updated = data if result is None else result
        atomic_write_json(path, updated)
        return updated
