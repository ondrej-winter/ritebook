"""Create a personal starter TOML manifest without replacing an existing entry."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

from ritebook.adapters.outbound.filesystem.user_requirements import user_requirements_path
from ritebook.features.skill_installation.adapters.outbound.safe_filesystem import (
    open_verified_directory,
    require_directory_identity,
)
from ritebook.features.skill_installation.application.errors import InstallationPersistenceError, UnsafeInstallPathError

if TYPE_CHECKING:
    from collections.abc import Mapping

_USER_TEMPLATE = """\
# Add exact skills or collections from an index registered with ritebook indexes add.
# Refresh the selected skills from any directory with ritebook skills sync --user.
skills = [
  # { name = "my-index/code-review", target = "claude" },
  # { name = "my-index/code-review", target = "copilot" },
]

# Paths are relative to your home directory.
[targets]
"""


class TomlUserRequirementsWriter:
    """Persist the personal manifest at its canonical filesystem location."""

    def create(self, targets: Mapping[str, str]) -> str:
        """Create the starter manifest relative to its verified parent descriptor."""
        content = _USER_TEMPLATE + "".join(f"{nickname} = {json.dumps(path)}\n" for nickname, path in targets.items())
        try:
            path = user_requirements_path()
            with open_verified_directory(path.parent, create=True, label="user config directory") as parent_fd:
                require_directory_identity(path.parent, parent_fd)
                try:
                    descriptor = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent_fd)
                except FileExistsError as err:
                    msg = f"user requirements file already exists: {path}"
                    raise InstallationPersistenceError(msg) from err
                with os.fdopen(descriptor, "w", encoding="utf-8") as file:
                    file.write(content)
        except (OSError, RuntimeError, UnsafeInstallPathError) as err:
            msg = "unable to safely create ~/.config/ritebook.toml"
            raise InstallationPersistenceError(msg) from err
        return str(path)
