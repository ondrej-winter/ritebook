"""Application errors for publisher workflows."""


class PublisherError(Exception):
    """Base application error for publisher workflows."""


class PublishIndexDiscoveryError(PublisherError):
    """Raised when skills cannot be discovered for index publication."""


class PublishIndexWriteError(PublisherError):
    """Raised when a publisher index cannot be written."""

    def __init__(self, message: str, *, temporary_filename: str | None = None) -> None:
        """Retain the filename when an owned temporary file could not be removed."""
        super().__init__(message)
        self.temporary_filename = temporary_filename
