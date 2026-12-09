"""Skill contribution command handler for the Ritebook CLI adapter."""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING, TextIO

from ritebook.features.skill_contribution.application.dtos import (
    PublishSkillChangeCommand,
    SkillChangeStatus,
)
from ritebook.features.skill_contribution.application.errors import (
    SkillContributionError,
)
from ritebook.shared_kernel import escape_terminal_control_characters

if TYPE_CHECKING:
    import argparse

    from ritebook.features.skill_contribution.application.dtos import (
        PreparedContribution,
    )
    from ritebook.features.skill_contribution.application.ports import (
        PublishSkillChangePort,
    )


def run_publish_skill_change(
    args: argparse.Namespace,
    *,
    publish_skill_change: PublishSkillChangePort,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    """Run publish-skill-change against the injected application port."""
    try:
        command = PublishSkillChangeCommand(
            skill_reference=args.skill_reference[0],
            additional_skill_references=tuple(args.skill_reference[1:]),
            lockfile_path=args.lockfile,
            contribution_root=args.contribution_root,
            requirements_file=args.requirements_file,
        )
        result = publish_skill_change.execute(command)
    except (SkillContributionError, ValueError) as err:
        detail = escape_terminal_control_characters(str(err))
        print(f"ritebook: error: {detail}", file=stderr)
        return 1

    prepared = result.prepared_contribution
    if prepared is not None:
        _print_prepared_contribution(prepared, stdout=stdout)
    if result.unchanged or (result.status is SkillChangeStatus.NO_CHANGES and not result.already_upstream):
        names = ", ".join(result.unchanged or (result.skill_reference,))
        print(f"No local changes to publish for {names}", file=stdout)
    if result.lockfile_error is not None:
        names = ", ".join(result.already_upstream)
        detail = escape_terminal_control_characters(result.lockfile_error)
        print(f"ritebook: error: lockfile update for {names} failed: {detail}", file=stderr)
        if prepared is not None:
            checkout = escape_terminal_control_characters(prepared.checkout_path)
            print(f"Retained review commit {prepared.commit_hash} in {checkout}.", file=stderr)
        return 1
    if result.already_upstream:
        names = ", ".join(result.already_upstream)
        target = escape_terminal_control_characters(result.review_target or "")
        lockfile = escape_terminal_control_characters(result.updated_lockfile or "")
        suffix = " No contribution created." if prepared is None else ""
        print(f"Already upstream on {target}: {names}; updated {lockfile}.{suffix}", file=stdout)
    return 0


def _print_prepared_contribution(
    prepared: PreparedContribution,
    *,
    stdout: TextIO,
) -> None:
    print(f"Prepared contribution for {', '.join(prepared.skill_references)}", file=stdout)
    print(f"Branch: {prepared.branch_name}", file=stdout)
    print(f"Commit: {prepared.commit_hash}", file=stdout)
    print(f"Checkout: {escape_terminal_control_characters(prepared.checkout_path)}", file=stdout)
    if prepared.review_target is not None:
        print(f"Review target: {escape_terminal_control_characters(prepared.review_target)}", file=stdout)
    if (
        prepared.push_command is not None
        and escape_terminal_control_characters(prepared.checkout_path) == prepared.checkout_path
    ):
        checkout_path = shlex.quote(prepared.checkout_path)
        print(f"Next: cd {checkout_path} && {prepared.push_command}", file=stdout)
        return
    print(
        "Next: inspect the checkout and push or share the branch manually; no usable origin remote is configured.",
        file=stdout,
    )
