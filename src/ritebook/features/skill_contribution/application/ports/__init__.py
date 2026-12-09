"""Application ports for skill contribution workflows."""

from ritebook.features.skill_contribution.application.ports import (
    index_regenerator,
    publish_skill_change,
    review,
)

ContributionReviewPort = review.ContributionReviewPort
ContributionSelectionPort = review.ContributionSelectionPort
IndexRegeneratorPort = index_regenerator.IndexRegeneratorPort
LandedContributionPort = review.LandedContributionPort
PublishSkillChangePort = publish_skill_change.PublishSkillChangePort

__all__ = [
    "ContributionReviewPort",
    "ContributionSelectionPort",
    "IndexRegeneratorPort",
    "LandedContributionPort",
    "PublishSkillChangePort",
]
