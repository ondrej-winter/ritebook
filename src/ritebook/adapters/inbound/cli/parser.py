"""Argument parser construction for the Ritebook CLI adapter."""

from __future__ import annotations

import argparse
from typing import Never, override

from ritebook import __version__
from ritebook.shared_kernel import escape_terminal_control_characters

LINT_SKILLS_COMMAND = "lint-skills"
PUBLISH_INDEX_COMMAND = "publish-index"
ADD_INDEX_COMMAND = "add-index"
LIST_INDEXES_COMMAND = "list-indexes"
LIST_SKILLS_COMMAND = "list-skills"
UPDATE_INDEX_COMMAND = "update-index"
INSTALL_SKILL_COMMAND = "install-skill"
INSTALL_COMMAND = "install"
INIT_USER_COMMAND = "init-user"
PUBLISH_SKILL_CHANGE_COMMAND = "publish-skill-change"


class _TerminalSafeArgumentParser(argparse.ArgumentParser):
    """Keep untrusted terminal controls and URL credentials out of usage errors."""

    @override
    def error(self, message: str) -> Never:
        # argparse can quote rejected arguments before any feature validates them.
        # A URL can carry secrets in its authority, query, or fragment.
        if "://" in message:
            message = "invalid arguments; see usage above for supported commands and options"
        super().error(escape_terminal_control_characters(message))


def build_parser() -> argparse.ArgumentParser:
    """Build the Ritebook command-line argument parser."""
    parser = _TerminalSafeArgumentParser(
        prog="ritebook",
        description="Manage Agent Skills and published skill indexes.",
        epilog="Run 'ritebook <group> <command> --help' for command-specific help.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    commands = parser.add_subparsers(
        dest="command_group",
        required=True,
        metavar="{skills,indexes}",
    )
    _add_commands(commands)
    return parser


def _add_commands(commands: argparse._SubParsersAction) -> None:
    skills = commands.add_parser(
        "skills",
        help="Manage skills and skill workflows.",
        description="Validate, browse, install, synchronize, and contribute skills.",
    )
    skill_commands = skills.add_subparsers(
        dest="skill_command",
        required=True,
        metavar="{lint,list,install,init,sync,contribute}",
    )
    _add_lint_skills_parser(skill_commands)
    _add_list_skills_parser(skill_commands)
    _add_install_skill_parser(skill_commands)
    _add_init_user_parser(skill_commands)
    _add_install_parser(skill_commands)
    _add_publish_skill_change_parser(skill_commands)

    indexes = commands.add_parser(
        "indexes",
        help="Manage published skill indexes.",
        description="Publish, register, inspect, and refresh skill indexes.",
    )
    index_commands = indexes.add_subparsers(
        dest="index_command",
        required=True,
        metavar="{publish,add,list,update}",
    )
    _add_publish_index_parser(index_commands)
    _add_add_index_parser(index_commands)
    _add_list_indexes_parser(index_commands)
    _add_update_index_parser(index_commands)


def _add_lint_skills_parser(
    commands: argparse._SubParsersAction,
) -> None:
    parser = commands.add_parser(
        "lint",
        help="Validate skill headers.",
        description="Validate every discovered SKILL.md below an explicit root.",
    )
    _set_command_default(parser, LINT_SKILLS_COMMAND)
    parser.add_argument(
        "--root",
        dest="skills_root",
        required=True,
        metavar="PATH",
        help="Explicit root directory to scan for SKILL.md files.",
    )


def _add_publish_index_parser(
    commands: argparse._SubParsersAction,
) -> None:
    parser = commands.add_parser(
        "publish",
        help="Generate a publisher skill index.",
        description="Validate skills and write ritebook-index.json at the root of a Git working tree.",
    )
    _set_command_default(parser, PUBLISH_INDEX_COMMAND)
    parser.add_argument(
        "--skills-root",
        action="append",
        required=True,
        metavar="PATH",
        help="One root directory to scan, at or below the Git working-tree root.",
    )
    parser.add_argument(
        "--name",
        dest="index_name",
        required=True,
        metavar="NAME",
        help="Stable kebab-case name for ritebook-index.json metadata.",
    )


def _add_add_index_parser(
    commands: argparse._SubParsersAction,
) -> None:
    parser = commands.add_parser(
        "add",
        help="Register a Git-backed skill index.",
        description="Register and cache an index from a Git URL or local repository.",
    )
    _set_command_default(parser, ADD_INDEX_COMMAND)
    parser.add_argument(
        "--source",
        required=True,
        metavar="GIT_SOURCE",
        help="Git URL or local Git repository path.",
    )
    parser.add_argument("--alias", metavar="ALIAS", help="Local index namespace.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing alias.",
    )
    parser.add_argument(
        "--registry-path",
        metavar="PATH",
        help="Override the indexes.json registry path.",
    )
    parser.add_argument(
        "--cache-root",
        metavar="PATH",
        help="Override the Ritebook cache root.",
    )


def _add_list_indexes_parser(
    commands: argparse._SubParsersAction,
) -> None:
    parser = commands.add_parser("list", help="List registered skill indexes.")
    _set_command_default(parser, LIST_INDEXES_COMMAND)
    parser.add_argument(
        "--registry-path",
        metavar="PATH",
        help="Override the indexes.json registry path.",
    )


def _add_list_skills_parser(
    commands: argparse._SubParsersAction,
) -> None:
    parser = commands.add_parser(
        "list",
        help="List skills from cached indexes.",
        description="Browse skills from locally cached registered indexes.",
    )
    _set_command_default(parser, LIST_SKILLS_COMMAND)
    parser.add_argument(
        "--index",
        dest="index_name",
        metavar="ALIAS",
        help="Limit results to one local index alias.",
    )
    parser.add_argument(
        "--registry-path",
        metavar="PATH",
        help="Override the indexes.json registry path.",
    )
    parser.add_argument(
        "--show-description",
        action="store_true",
        help="Append cached skill descriptions to the output.",
    )


def _add_update_index_parser(
    commands: argparse._SubParsersAction,
) -> None:
    parser = commands.add_parser(
        "update",
        help="Refresh registered skill indexes.",
        description="Refresh one registered index or all registered indexes.",
    )
    _set_command_default(parser, UPDATE_INDEX_COMMAND)
    parser.set_defaults(requires_update_target=True)
    parser.add_argument("name", nargs="?", metavar="ALIAS", help="Local index alias.")
    parser.add_argument(
        "--all",
        action="store_true",
        help="Refresh all registered indexes.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Rebuild managed source clones and cached index files.",
    )
    parser.add_argument(
        "--registry-path",
        metavar="PATH",
        help="Override the indexes.json registry path.",
    )
    parser.add_argument(
        "--cache-root",
        metavar="PATH",
        help="Override the Ritebook cache root.",
    )


def _add_install_skill_parser(
    commands: argparse._SubParsersAction,
) -> None:
    parser = commands.add_parser(
        "install",
        help="Install one cached skill.",
        description=("Install one exact skill reference into an explicit target directory."),
    )
    _set_command_default(parser, INSTALL_SKILL_COMMAND)
    parser.add_argument(
        "skill_reference",
        metavar="SKILL",
        help="Fully qualified <local-alias>/<skill-path> reference.",
    )
    parser.add_argument(
        "--target",
        required=True,
        metavar="PATH",
        help="Target skill directory.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace any existing safe target directory.",
    )
    parser.add_argument(
        "--registry-path",
        metavar="PATH",
        help="Override the indexes.json registry path.",
    )
    parser.add_argument(
        "--installation-registry-path",
        metavar="PATH",
        help="Override the generated installations.json state path.",
    )


def _add_init_user_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        "init",
        help="Create a starter requirements file.",
        description="Create ~/.config/ritebook.toml without overwriting an existing file.",
    )
    _set_command_default(parser, INIT_USER_COMMAND)
    parser.add_argument("--user", required=True, action="store_true", help="Initialize personal skill requirements.")


def _add_install_parser(
    commands: argparse._SubParsersAction,
) -> None:
    parser = commands.add_parser(
        "sync",
        help="Install skills declared in ritebook.toml.",
        description="Install skills declared in a Ritebook requirements file.",
    )
    _set_command_default(parser, INSTALL_COMMAND)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--file",
        default="ritebook.toml",
        dest="requirements_file",
        metavar="PATH",
        help="Requirements file to read (default: ritebook.toml).",
    )
    scope.add_argument(
        "--user",
        action="store_true",
        help="Sync personal skills from ~/.config/ritebook.toml.",
    )
    parser.add_argument(
        "--skip-index-refresh",
        action="store_true",
        help="Use verified existing index bindings without advancing their snapshots.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace existing declared safe target directories.",
    )
    parser.add_argument(
        "--registry-path",
        metavar="PATH",
        help="Override the indexes.json registry path.",
    )
    parser.add_argument(
        "--lockfile",
        metavar="PATH",
        help="Override the generated ritebook.lock path for project sync.",
    )


def _add_publish_skill_change_parser(
    commands: argparse._SubParsersAction,
) -> None:
    parser = commands.add_parser(
        "contribute",
        help="Prepare selected installed skill changes for review.",
        description="Prepare one local review from exact installed skill references.",
    )
    _set_command_default(parser, PUBLISH_SKILL_CHANGE_COMMAND)
    parser.add_argument(
        "skill_reference",
        nargs="+",
        metavar="SKILL",
        help="Fully qualified <local-alias>/<skill-path> reference.",
    )
    parser.add_argument(
        "--lockfile",
        metavar="PATH",
        help="Override the ritebook.lock path.",
    )
    parser.add_argument(
        "--file",
        dest="requirements_file",
        metavar="PATH",
        help="Select the manifest used to resolve installed targets.",
    )
    parser.add_argument(
        "--contribution-root",
        metavar="PATH",
        help="Override the root for isolated contribution checkouts.",
    )


def _set_command_default(
    parser: argparse.ArgumentParser,
    command: str,
) -> None:
    parser.set_defaults(command=command)
