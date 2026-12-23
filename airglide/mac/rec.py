"""The microphone on macOS: 16 kHz mono s16 to stdout, like `pw-record - ` on Linux.

Run as `python -m airglide.mac.rec`; stops when the reader closes the pipe or on SIGTERM.
"""
from __future__ import annotations

import signal
import sys


def main() -> int:
    import sounddevice as sd
    out = sys.stdout.buffer
    stop = []
    signal.signal(signal.SIGTERM, lambda *a: stop.append(1))
    with sd.RawInputStream(samplerate=16000, channels=1, dtype="int16", blocksize=1600) as stream:
        while not stop:
            data, _ = stream.read(1600)
            try:
                out.write(bytes(data))
                out.flush()
            except (BrokenPipeError, ValueError):
                break
    return 0


if __name__ == "__main__":
    sys.exit(main())
