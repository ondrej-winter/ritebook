"""Source registrations retained for explicit legacy-registry rebuilding."""

from dataclasses import dataclass

from ritebook.features.index_registry.application.dtos.index_registry import IndexSourceType
from ritebook.features.index_registry.application.dtos.source_locator import require_registered_git_url
from ritebook.shared_kernel import require_index_name
from ritebook.shared_kernel.text_safety import require_portable_text


@dataclass(frozen=True)
class RecoverableIndex:
    """A validated source locator without trusted cache or provenance metadata."""

    name: str
    source: str
    source_type: IndexSourceType

    def __post_init__(self) -> None:
        """Validate the only legacy fields recovery may consume."""
        require_index_name(self.name, field_name="Local alias")
        require_portable_text(self.source, field_name="Index source")
        if not self.source.strip():
            msg = "Index source must not be empty."
            raise ValueError(msg)
        if self.source_type is IndexSourceType.GIT_URL:
            require_registered_git_url(self.source)
