"""Optional, credential-free polling evidence for the Windows launcher."""
import os
from pathlib import Path


def record_poll(status):
    directory = os.getenv("SMARTBOARD_POLL_DIRECTORY")
    if directory:
        try:
            (Path(directory) / f"poll-{os.getpid()}.txt").write_text(status, encoding="ascii")
        except OSError:
            pass  # Diagnostics must never interrupt a service.
