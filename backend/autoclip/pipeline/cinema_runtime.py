"""Serialize local video diffusion across the film and music workspaces."""

from contextlib import contextmanager
from threading import Lock

_device = Lock()


@contextmanager
def acquire_local(cancelled):
    while not _device.acquire(timeout=0.25):
        if cancelled():
            raise RuntimeError("Generation cancelled while waiting for the local GPU.")
    try:
        if cancelled():
            raise RuntimeError("Generation cancelled.")
        yield
    finally:
        _device.release()
