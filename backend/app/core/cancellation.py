from __future__ import annotations

import threading


class OperationCancelledError(RuntimeError):
    """Raised by cooperative work when its cancellation event is set."""


def ensure_not_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise OperationCancelledError("operation cancelled")
