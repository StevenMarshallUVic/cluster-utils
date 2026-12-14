"""Handle running functions from command line.

NOTE: Must be backward compatible with python 3.9.25 for use on clusters.
"""

# Needed for backward compatibility of type hints using pipe operator
from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
from collections.abc import Iterable
from logging import StreamHandler
from pathlib import Path

from cluster_utils import get_cluster_utils_version, get_project_dir
from cluster_utils._config import ClusterUtilsConfig
from cluster_utils._paths import ProjectPaths
from cluster_utils.data import add_argument_to_parser
from cluster_utils.utils import ON_CLUSTER, PythonPackage, io, project_init
from cluster_utils.utils.logging import get_logging_manager
from cluster_utils.utils.venv import VenvCreator

if ON_CLUSTER:
    from cluster_utils.utils.lmod import LmodModuleLoader

logger = logging.getLogger(Path(__file__).name)
get_logging_manager().redirect_all_logging_to_handler(
    StreamHandler(stream=sys.stdout)
)


def initialize_project(arguments: Iterable[str] | None = None) -> None:
    """Command for initializing a project's file structure for use with
    the cluster-utils framework.

    Parameters
    ----------
    arguments
        (Optional) When provided, uses given args instead of command line args.
    """

    logger.info("Initializing project...")
    logger.debug("Parsing project initialization command line arguments...")
    parser = argparse.ArgumentParser(
        prog="Cluster Project Initialization",
        description="Handles initializing project for use with cluster-utils "
                    "framework.",
        add_help=True,
    )
    project_init.ProjectInitParams.add_arguments(parser)
    args = parser.parse_args(arguments)
    logger.debug("Project initialization command line arguments parsed!")

    logger.debug("Creating project initialization parameters from arguments...")
    project_init_params = project_init.ProjectInitParams.from_args(args)
    logger.debug("Project initialization parameters created!")

    logger.debug("Performing project initialization...")
    project_init.initialize_project(project_init_params)
    logger.info("Project initialized!")


def update(arguments: Iterable[str] | None = None) -> None:
    """Update virtual environment to latest version.

    Parameters
    ----------
    arguments
        (Optional) When provided, uses given args instead of command line args.
    """

    logger.info("Updating virtual environment...")
    logger.debug("Parsing update command line arguments...")
    parser = argparse.ArgumentParser(
        prog="Cluster Updater",
        description="Handles updating virtual environment.",
        add_help=True,
    )
    add_argument_to_parser(
        parser,
        None,
        None,
        "--project-dir",
        help="(Optional) Root directory of project to initialize. "
             "When not provided, infers project directory from relative "
             "file structure of python virtual environment.",
        type=Path,
        default=get_project_dir(),
        required=False,
    )
    add_argument_to_parser(
        parser,
        None,
        None,
        "-b", "--branch",
        help="(Optional) GitHub branch or tag to use for "
             "cluster-utils package. "
             "When not provided, uses latest update from main branch.",
        type=str,
        required=False,
    )
    args, _ = parser.parse_known_args(arguments)
    logger.debug("Command line arguments parsed!")

    logger.debug("Reading data from arguments...")
    paths = ProjectPaths(args.project_dir.resolve())
    if not paths.pyproject_toml.is_file():
        raise FileNotFoundError(
            f"Could not find config TOML at '{paths.pyproject_toml}'. "
            "Have you run `cluster-init` on this project?"
        )

    config = ClusterUtilsConfig.from_toml(paths.pyproject_toml)
    requirements_file = config.login_environment.requirements_file
    logger.debug("Data read!")

    requirements: tuple[PythonPackage] = tuple()
    if requirements_file is not None:
        if requirements_file.is_file():
            requirements = tuple(
                PythonPackage.from_requirements_txt(requirements_file)
            )
        else:
            logger.warning(
                "Python login requirements file path specified at '%s', "
                "but no requirements file found.",
                requirements_file,
            )

    logger.debug("Performing update...")
    previous_cluster_utils_version = get_cluster_utils_version()
    VenvCreator(
        paths=paths.venv_paths,
        requirements=requirements,
        cluster_utils_branch=getattr(args, "branch", None)
    ).create_and_initialize_venv()
    new_cluster_utils_version = get_cluster_utils_version()
    if new_cluster_utils_version != previous_cluster_utils_version:
        logger.info(
            "Updated 'cluster-utils' from '%s' to '%s'.",
            previous_cluster_utils_version,
            new_cluster_utils_version,
        )
    logger.info("Virtual environment updated!")


def perform_run(arguments: Iterable[str] | None = None) -> None:
    """Command for submitting a run from a login node.

    Parameters
    ----------
    arguments
        (Optional) When provided, uses given args instead of command line args.
    """

    logger.debug("Parsing run command line arguments...")
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "-h", "--help",
        help="show this help message and exit",
        action="store_true",
    )
    args, _ = parser.parse_known_args(arguments)
    logger.debug("Run command line arguments parsed!")

    paths = ProjectPaths(get_project_dir())
    if args.help:
        logger.debug("Building help display...")
        from cluster_utils._cluster_runner import get_argument_sources_for_stage
        help_parser = argparse.ArgumentParser(
            prog="Cluster Run Launcher",
            description="Handles launching a run on a cluster.",
            add_help=True,
        )
        arg_sources = get_argument_sources_for_stage(
            arguments=["--project-dir", str(paths.project_dir)]
        )
        for arg_source in arg_sources:
            arg_source.add_arguments(help_parser)

        help_parser.parse_args(arguments)
        return

    logger.info("Performing run...")
    if not is_project_paths_initialized(paths):
        raise RuntimeError(
            "Trying to perform run on project that has not been initialized. "
            "Run `cluster-init` first to initialize project file structure."
        )

    config = ClusterUtilsConfig.from_toml(paths.pyproject_toml)
    if ON_CLUSTER:
        logger.info("Initializing modules...")
        LmodModuleLoader().purge_and_load_modules(
            config.login_environment.modules
        )

    logger.info("Passing execution to virtual environment in background...")
    sys.stdout.flush()

    # TODO: Find way to remove case where errors are written to stdout after
    #  execution is passed to background thread
    #  - Maybe just call specific method now since we don't need to call as
    #     a module?
    #  - Might not even need to do all the VENV stuff after testing is done so
    #     passing to new session might become obsolete?
    subprocess.Popen(
        [
            "bash", "-c",
            (
                f"source {paths.venv_paths.venv_activate_script} "
                f"&& python -u -m cluster_utils._cluster_runner "
                f"--log-level {logger.getEffectiveLevel()} "
                f"--project-dir {paths.project_dir} "
                f"{' '.join(sys.argv[1:])}"
            ),
        ],
        env=os.environ.copy(),
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        encoding="utf-8",
    )
    sys.exit(0)


def perform_compute(arguments: Iterable[str] | None = None) -> None:
    """Command for performing compute logic on a compute node.

    Parameters
    ----------
    arguments
        (Optional) When provided, uses given args instead of command line args.
    """

    logger.debug("Parsing compute command line arguments...")
    from cluster_utils._cluster_runner import RunnerStage, main
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "-h", "--help",
        help="show this help message and exit",
        action="store_true",
    )
    args, _ = parser.parse_known_args(arguments)
    logger.debug("Compute command line arguments parsed!")

    if args.help:
        logger.debug("Building help display...")
        from cluster_utils._cluster_runner import get_argument_sources_for_stage
        help_parser = argparse.ArgumentParser(
            prog="Cluster Compute Launcher",
            description="Handles performing a job on a compute node.",
            add_help=True,
        )

        # Simplifies case when user calls help from login node
        if "--project-dir" not in sys.argv[1:]:
            sys.argv += ["--project-dir", str(get_project_dir())]

        arg_sources = get_argument_sources_for_stage(
            stage=RunnerStage.COMPUTE,
            arguments=sys.argv[1:]
        )
        for arg_source in arg_sources:
            arg_source.add_arguments(help_parser)

        help_parser.parse_args(arguments)
        return

    logger.info("Performing compute stage...")
    main(
        arguments=[
            "--runner-stage", RunnerStage.COMPUTE.name,
            "--log-level", str(logger.getEffectiveLevel()),
        ] + sys.argv[1:],
    )
    logger.info("Compute stage complete!")


def is_project_paths_initialized(paths: ProjectPaths) -> bool:
    """Determine whether a project directory structure reflects a
    properly initialized project.

    Parameters
    ----------
    paths
        Paths for project.

    Returns
    -------
    bool
        Whether the project directory structure reflects a properly
        initialized project.
    """

    missing_template_files = io.get_missing_files(paths.template_paths)
    if len(missing_template_files) > 0:
        for missing_template_file in missing_template_files:
            logger.warning(
                "Could not find file at '%s'.",
                missing_template_file,
            )
        return False

    return True


def is_project_dir_initialized(project_dir: Path) -> bool:
    """Determine whether a project directory structure reflects a
    properly initialized project.

    Parameters
    ----------
    project_dir
        Root directory of the project.

    Returns
    -------
    bool
        Whether the project directory structure reflects a properly
        initialized project.
    """

    return is_project_paths_initialized(ProjectPaths(project_dir))
