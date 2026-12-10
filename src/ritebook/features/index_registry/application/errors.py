"""Application errors for consumer index registration."""


class IndexRegistryError(Exception):
    """Base class for user-facing index registry errors."""


class DuplicateIndexNameError(IndexRegistryError):
    """Raised when adding an index would replace an existing local alias."""

    def __init__(self, name: str) -> None:
        """Build a duplicate-local-alias error for CLI rendering."""
        super().__init__(
            f"local alias {name} already exists; use --force to replace it",
        )


class UnknownIndexNameError(IndexRegistryError):
    """Raised when selecting an unregistered local alias."""

    def __init__(self, name: str) -> None:
        """Build an unknown-local-alias error for CLI rendering."""
        super().__init__(f"local alias {name} is not registered")


class InvalidPublishedIndexError(IndexRegistryError):
    """Raised when a published index cannot be accepted by the registry."""


class IndexRegistryPersistenceError(IndexRegistryError):
    """Raised when registry metadata cannot be loaded or saved."""


class RegistryDurabilityError(IndexRegistryPersistenceError):
    """The new registry is visible, but either binding could survive a system crash."""


class IndexRegistryBusyError(IndexRegistryPersistenceError):
    """Raised when another process owns the requested registry lock."""


class IndexCacheError(IndexRegistryError):
    """Raised when cached index contents cannot be written."""


class DamagedIndexGenerationError(IndexCacheError):
    """Raised when an existing digest-named generation contains different bytes."""


class IndexSourceError(IndexRegistryError):
    """Raised when a Git source cannot be prepared or refreshed."""
