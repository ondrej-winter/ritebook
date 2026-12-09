"""Application errors for skill contribution workflows."""


class SkillContributionError(Exception):
    """Base class for user-facing skill contribution errors."""


class ContributionLockfileReadError(SkillContributionError):
    """Raised when a contribution lockfile cannot be read or parsed."""


class ContributionLockfileEntryNotFoundError(SkillContributionError):
    """Raised when no publishable lockfile entry matches a reference."""


class MissingInstalledSkillTargetError(SkillContributionError):
    """Raised when the installed skill target is missing or unusable."""


class SkillContributionValidationError(SkillContributionError):
    """Raised when changed skill validation fails before commit creation."""


class ContributionIndexRegenerationError(SkillContributionError):
    """Raised when contribution index regeneration fails before commit creation."""


class ContributionGitError(SkillContributionError):
    """Raised when isolated contribution Git operations fail."""


class UnsafeContributionPathError(SkillContributionError):
    """Raised when a contribution path escapes an approved boundary."""


class LandedContributionUpdateError(SkillContributionError):
    """An installation-owned lockfile update failed."""
