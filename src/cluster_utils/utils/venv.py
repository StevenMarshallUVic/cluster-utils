"""Create and manage Python virtual environments.

NOTE: Must be backward compatible with python 3.9.25 for use on clusters.
"""

from __future__ import annotations
import logging
import os
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterable

from setuptools_scm import get_version
from packaging.version import Version

from cluster_utils import CLUSTER_UTILS_PACKAGE_NAME, CLUSTER_UTILS_PACKAGE_URL
from cluster_utils._paths import VenvPaths
from cluster_utils.utils import PythonPackage, ON_CLUSTER

logger = logging.getLogger(Path(__file__).name)


CLUSTER_UTILS_PACKAGE = PythonPackage(
    name=CLUSTER_UTILS_PACKAGE_NAME,
    link=CLUSTER_UTILS_PACKAGE_URL,
)


def get_project_version(project_dir: Path) -> Version:
    """Get the current version of a project.

    Uses `setuptools_scm` to parse version from `pyproject.toml` and Git tags.

    Parameters
    ----------
    project_dir
        Project to get version for.

    Returns
    -------
    Version
        Version of the project.
    """

    return Version(get_version(root=project_dir))


@dataclass(frozen=True)
class VenvCreator:
    """Handles creating Python virtual environments.

    Attributes
    ----------
    paths
        Paths for the virtual environment.
    requirements
        Python packages to install into virtual environment.
    """

    paths: VenvPaths
    requirements: tuple[PythonPackage, ...] = tuple()
    cluster_utils_branch: str | None = None

    @property
    def active_python(self) -> str:
        """Which python executable to use."""
        return "python" if ON_CLUSTER else sys.executable

    @property
    def _pip_arguments(self) -> list[str]:
        """Subprocess arguments for running a pip command within environment.

        Raises
        ------
        FileNotFoundError
            If virtual environment executable is not found.
        """

        if not self.paths.venv_python.is_file():
            raise FileNotFoundError(
                f"Could not find venv executable at {self.paths.venv_python}"
            )

        return [str(self.paths.venv_python), "-m", "pip"]

    @property
    def _default_requirements(self) -> tuple[PythonPackage]:
        """Python packages that are always required."""

        cluster_utils_package: PythonPackage
        if self.cluster_utils_branch is None:
            cluster_utils_package = CLUSTER_UTILS_PACKAGE
        else:
            if CLUSTER_UTILS_PACKAGE.link is None:
                raise RuntimeError(
                    f"Cluster utils package must have `link` field assigned."
                )

            cluster_utils_package = replace(
                CLUSTER_UTILS_PACKAGE,
                link=(CLUSTER_UTILS_PACKAGE.link
                      + f"@{self.cluster_utils_branch}"
                )
            )

        return tuple([
            cluster_utils_package,
        ])

    @property
    def _all_requirements(self) -> list[PythonPackage]:
        """All python package requirements.

        Includes both requirements specified by user and defaults required
        for core package functionality.
        """

        return (
            list(self._default_requirements)
            + list(self.requirements)
        )

    @property
    def all_requirements_args(self) -> list[str]:
        """All required packages in a form that can be passed as arguments
        to subprocess."""

        return [r.requirement_str for r in self._all_requirements]

    @property
    def current_pip_version(self) -> str:
        """Current version of this environment's pip package."""

        process = subprocess.run(
            self._pip_arguments + ["--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        return process.stdout.strip()

    @property
    def installed_packages(self) -> list[PythonPackage]:
        """All currently installed packages."""

        process = subprocess.run(
            self._pip_arguments + ["list"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        return PythonPackage.from_pip_list_cmd_output(process.stdout.strip())

    def create_and_initialize_venv(self) -> None:
        """Perform full virtual environment setup.

        Raises
        ------
        RuntimeError
            If one or more requirements fail to install.
        """

        self.initialize_base_venv()
        self.upgrade_pip()
        self.install_requirements()
        missing_reqs = self.find_missing_requirements(
            self._all_requirements,
            self.installed_packages,
        )
        if missing_reqs:
            nl = "\n"
            raise RuntimeError(
                f"One or more requirements failed to install: "
                f"{nl}{nl.join([r.requirement_str for r in missing_reqs])}"
            )
        self.source_venv()

    def initialize_base_venv(self) -> None:
        """Generate base virtual environment."""

        logger.debug("Initializing Python virtual environment...")
        if self.paths.venv_dir.is_dir():
            logger.debug("Virtual environment already exists!")
            return

        process = subprocess.run(
            [self.active_python, "-m", "venv", self.paths.venv_dir],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        if process.returncode != 0:
            raise RuntimeError(
                f"Python virtual environment initialization failed with "
                f"return code {process.returncode}. "
                f"Stdout:\n{process.stdout}\n"
                f"Stderr:\n{process.stderr}\n"
            )
        logger.debug("Virtual environment created!")

    def upgrade_pip(self) -> None:
        """Upgrade pip to latest version."""

        logger.debug("Upgrading pip...")
        args = self._pip_arguments + ["install"]
        if ON_CLUSTER:
            args.append("--no-index")

        args.extend(["--upgrade", "pip"])

        process = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        if process.returncode != 0:
            raise RuntimeError(
                f"Pip upgrade failed with return code {process.returncode}. "
                f"Stdout:\n{process.stdout}\n"
                f"Stderr:\n{process.stderr}\n"
            )
        logger.debug("Pip upgraded!")

    def install_requirements(self) -> None:
        """Install python package requirements."""

        logger.debug(
            "Installing %s requirements...",
            len(self._all_requirements),
        )
        args = self._pip_arguments + ["install"]
        if ON_CLUSTER:
            args.append("--no-index")

        args.extend(self.all_requirements_args)
        process = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        if process.returncode != 0:
            raise RuntimeError(
                f"Python requirement installation failed with "
                f"return code {process.returncode}. "
                f"Stdout:\n{process.stdout}\n"
                f"Stderr:\n{process.stderr}\n"
            )
        logger.debug("Requirements installed!")

    def source_venv(self) -> None:
        """Push virtual environment to head of PATH to mimic sourcing.

        Raises
        ------
        NotADirectoryError
            If virtual environment directories do not exist.
        """

        logger.debug("Sourcing virtual environment...")
        if not self.paths.venv_bin_dir.is_dir():
            raise NotADirectoryError(
                f"Could not find venv bin dir at '{self.paths.venv_bin_dir}'."
            )
        if not self.paths.venv_dir.is_dir():
            raise NotADirectoryError(
                f"Could not find venv dir at '{self.paths.venv_dir}'."
            )

        os.environ["PATH"] = str(
            self.paths.venv_bin_dir
        ) + os.pathsep + os.environ["PATH"]
        os.environ["VIRTUAL_ENV"] = str(self.paths.venv_dir)
        logger.debug("Virtual environment sourced!")

    @staticmethod
    def create_wheelhouse(
            package_url: str,
            wheelhouse_output_dir: Path | None = None
    ) -> None:
        """Create wheelhouse for Python package hosted externally from pip.

        Parameters
        ----------
        package_url
            URL of package to create wheelhouse for.
        wheelhouse_output_dir
            Where to write wheelhouse files to.
        """

        logger.debug("Creating wheel from '%s'...", package_url)
        args = ["pip", "wheel", package_url]
        if wheelhouse_output_dir:
            args.extend(["-w", str(wheelhouse_output_dir)])

        process = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        if process.returncode != 0:
            raise RuntimeError(
                f"Python wheelhouse creation failed with "
                f"return code {process.returncode}. "
                f"Stdout:\n{process.stdout}\n"
                f"Stderr:\n{process.stderr}\n"
            )
        logger.debug(
            "Wheelhouse created at '%s'!",
            wheelhouse_output_dir,
        )

    @staticmethod
    def find_missing_requirements(
            requirements: Iterable[PythonPackage],
            installed: Iterable[PythonPackage],
    ) -> list[PythonPackage]:
        """Validate that all requirements are installed in environment.

        Parameters
        ----------
        requirements
            Requirements that should be installed.
        installed
            Packages which are currently installed.

        Returns
        -------
        list[PythonPackage]
            Packages that are required but not currently installed.
        """

        installed_name_to_package = {p.name: p for p in installed}
        missing_requirements = []
        for requirement in requirements:
            if (requirement.name not in installed_name_to_package
                    and requirement.name.replace("_", "-") not in installed_name_to_package):
                missing_requirements.append(requirement)

        return missing_requirements
