from abc import ABC, abstractmethod
from pathlib import Path


class UploadBlocked(RuntimeError):
    """The destination refused before the upload started (sign-in expired,
    quota used up). Nothing was created there, so the clip stays pending, and
    the run stops because every other clip would hit the same wall."""
    stop_run = True
    not_started = True


class NotSetUp(RuntimeError):
    """The destination has no account details yet. Only this destination is
    left out of the pass; the others carry on."""


class DestinationBlocked(RuntimeError):
    """This destination refused before anything was created there. The clip
    stays pending and this destination is left alone until the next pass.
    Unlike UploadBlocked it does not stop the other destinations."""
    not_started = True


class Adapter(ABC):
    """One destination. Add a platform by subclassing this."""

    name = ""

    @abstractmethod
    def upload(self, clip: Path, metadata: dict) -> str:
        """Upload the clip. `metadata` has title, description, tags,
        privacy_status. Return the platform's id for the upload."""

    @abstractmethod
    def status(self, id: str) -> dict:
        """Return the platform's view of an upload, e.g. {'state': ...}."""
