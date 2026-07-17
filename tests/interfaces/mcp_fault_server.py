import io
import sys
from pathlib import Path
from typing import BinaryIO

from calorie_tracker.interfaces import mcp_server


class _TeeRaw(io.RawIOBase):
    def __init__(self, stdout: BinaryIO, capture: BinaryIO) -> None:
        self._stdout = stdout
        self._capture = capture

    def writable(self) -> bool:
        return True

    def write(self, data: bytes | bytearray) -> int:
        self._stdout.write(data)
        self._stdout.flush()
        self._capture.write(data)
        self._capture.flush()
        return len(data)


def main() -> None:
    capture_path = Path(sys.argv[1])
    original_factory = mcp_server._create_services
    calls = 0

    def fault_on_second_call() -> object:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("fault-injection-secret")
        return original_factory()

    mcp_server._create_services = fault_on_second_call  # type: ignore[assignment]
    with capture_path.open("wb", buffering=0) as capture:
        tee = io.BufferedWriter(_TeeRaw(sys.stdout.buffer, capture))
        sys.stdout = io.TextIOWrapper(tee, encoding="utf-8", write_through=True)
        mcp_server.main()


if __name__ == "__main__":
    main()
