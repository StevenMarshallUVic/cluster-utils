"""Handle interacting with Lmod module management program on cluster.

NOTE: Only import this script if you've confirmed that the script is being
        run on a cluster. Otherwise, script initialization will raise errors
        if Lmod is not installed on the system.
NOTE: Must be backward compatible with python 3.9.25 for use on clusters.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from cluster_utils.utils import LMOD_ENV_VAR

logger = logging.getLogger(Path(__file__).name)

LMOD_INIT_DIR = Path(os.environ[LMOD_ENV_VAR]).parent.parent / "init"
if not LMOD_INIT_DIR.is_dir():
    raise NotADirectoryError(
        f"Lmod init directory not found at '{LMOD_INIT_DIR}'."
    )

sys.path.append(str(LMOD_INIT_DIR))
from env_modules_python import module as _lmod_module


@contextmanager
def filter_empty_fd_lines():
    """Capture all command output and filter to strip leading and trailing
    newlines.
    """

    # Create pipes
    out_r, out_w = os.pipe()
    err_r, err_w = os.pipe()

    # Store previous OS file descriptors
    old_stdout = os.dup(1)
    old_stderr = os.dup(2)

    try:
        # Flush any buffered output
        sys.stdout.flush()
        sys.stderr.flush()

        # Assign pipes to capture OS file descriptors (1=stdout, 2=stderr)
        os.dup2(out_w, 1)
        os.dup2(err_w, 2)

        # Yield to run any commands within captured pipes context
        yield
    finally:
        # Flush any buffered output
        sys.stdout.flush()
        sys.stderr.flush()

        # Restore original file descriptors
        os.dup2(old_stdout, 1)
        os.dup2(old_stderr, 2)

        # Close pipes
        os.close(out_w)
        os.close(err_w)

        # Close old file descriptors
        os.close(old_stdout)
        os.close(old_stderr)

        # Read captured bytes, decode, and write back non-empty lines
        for captured_pipe in [out_r, err_r]:
            with os.fdopen(
                    captured_pipe,
                    "r",
                    errors="replace",
                    encoding="utf-8",
            ) as out:
                output = out.read().strip()
                if output:
                    sys.stdout.write(output)


def module(*args):
    """Wrapper around Lmod module command that has improved handling of command
    output.

    Parameters
    ----------
    args
        Arguments to pass to Lmod ``module()`` command.
    """

    with filter_empty_fd_lines():
        return _lmod_module(*args)


@dataclass(frozen=True)
class LmodModuleLoader:
    """Handles loading modules using Lmod."""

    def purge_and_load_modules(
            self,
            modules: Iterable[str],
            force_purge: bool = True,
    ) -> None:
        """Purge existing modules, and then load modules.

        Parameters
        ----------
        modules
            Modules to load.
        force_purge
            Whether to force all modules to be purged.
        """

        self.purge_modules(force_purge)
        self.load_modules(modules)

    def purge_modules(self, force: bool = True) -> None:
        """Purge existing modules.

        Parameters
        ----------
        force
            Whether to force all modules to be purged.
        """

        logger.debug("Purging modules...")
        args = ["purge"]
        if force:
            logger.debug("Forcing all modules to be purged...")
            args.insert(0, "--force")

        module(*args)
        logger.debug("Modules purged.")

    def load_modules(self, modules: Iterable[str]) -> None:
        """Load multiple modules.

        Parameters
        ----------
        modules
            Modules to load.
        """

        logger.debug("Loading modules...")
        for m in modules:
            self.load_module(m)

    def load_module(self, module_name: str) -> None:
        """Load a module.

        Parameters
        ----------
        module_name
            Module to load.
        """

        logger.debug("Loading module '%s'...", module_name)
        module("load", module_name)

    def list_modules(self) -> None:
        """List all currently loaded modules."""

        module("list")
