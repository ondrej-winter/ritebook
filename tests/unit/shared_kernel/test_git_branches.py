import pytest

from ritebook.shared_kernel.git_branches import require_canonical_git_branch


@pytest.mark.parametrize("short", [".hidden", "feature/.hidden", "del\x7f", "control\x85", "surrogate\udfff"])
def test_persisted_branches_reject_invalid_components_and_nonportable_text(short: str) -> None:
    with pytest.raises(ValueError, match="Source branch"):
        require_canonical_git_branch(f"refs/heads/{short}", field_name="Source branch")


def test_persisted_unicode_branch_remains_valid() -> None:
    name = "refs/heads/releases/版本.2"
    assert require_canonical_git_branch(name, field_name="Source branch") == name
