"""Classes for running jobs on a cluster."""

from abc import ABC, abstractmethod
from collections.abc import Iterable
from pathlib import Path

from cluster_utils.data import (
    ArraySlurmJob,
    ComputePaths,
    LoginPaths,
    RunPaths,
    SoloSlurmJob,
)
from cluster_utils.utils import ArgParseable, staticclass


@staticclass
class LoginWorkflow(ABC):
    """Handles the portion of a workflow that is run on a login node.

    Notes
    -----
    There are multiple virtual methods that can be used to hook into various
    stages of the workflow to implement custom logic. These include:

    - ``pre_initialize``
    - ``post_initialize``
    - ``pre_job_submission``
    - ``post_job_submission``
    - ``pre_post_process``
    - ``post_post_process``
    """

    @classmethod
    @abstractmethod
    def jobs(cls) -> list[type[ArraySlurmJob | SoloSlurmJob]]:
        """Jobs to run. Jobs are submitted in this order."""
        raise NotImplementedError()

    @classmethod
    @abstractmethod
    def argument_sources(cls) -> list[type[ArgParseable]]:
        """Custom command line argument sources.

        To get instances of these sources, implement virtual method
        ``receive_argument_sources()``.
        """
        return []

    @classmethod
    @abstractmethod
    def transfer_input_to_run(
            cls,
            input_path: Path,
            run_paths: RunPaths,
    ) -> bool:
        """Abstract method for handling the transfer of inputs to the run.

        Parameters
        ----------
        input_path
            Path to input to handle transfer for.
        run_paths
            Paths for run to transfer input to.
        """
        raise NotImplementedError()

    @classmethod
    @abstractmethod
    def get_results_to_zip(
            cls,
            run_paths: RunPaths
    ) -> dict[str, dict[Path, Path]]:
        """Abstract method for identifying results to zip.

        Parameters
        ----------
        run_paths
            Paths for run to zip results for.

        Returns
        -------
        dict[str, dict[Path, Path]]
            Dictionary mapping the name of zip files
            (with ``.zip`` suffix omitted)
            to an inner dictionary mapping absolute paths of outputs to their
            paths relative to the root of the zip file.
        """
        raise NotImplementedError()

    # noinspection unused-parameter
    @classmethod
    def receive_argument_sources(
            cls,
            type_to_instance: dict[type[ArgParseable], ArgParseable],
    ) -> bool:
        """Receive instances of argument sources defined in
        ``argument_sources``, built from command line arguments.

        Parameters
        ----------
        type_to_instance
            Mapping between the type of the argument source and its instance.

        Returns
        -------
        bool
            Whether argument source instances were received as expected.
        """
        return True

    # noinspection unused-parameter
    @classmethod
    def pre_initialize(cls, paths: LoginPaths) -> bool:
        """Called before built-in initialization is performed."""
        return True

    # noinspection unused-parameter
    @classmethod
    def post_initialize(cls, paths: LoginPaths) -> bool:
        """Called after built-in initialization has been performed."""
        return True

    # noinspection unused-parameter
    @classmethod
    def pre_job_submission(cls, paths: LoginPaths) -> bool:
        """Called before Slurm jobs are submitted."""
        return True

    # noinspection unused-parameter
    @classmethod
    def post_job_submission(cls, paths: LoginPaths) -> bool:
        """Called after Slurm jobs are completed."""
        return True

    # noinspection unused-parameter
    @classmethod
    def pre_post_process(cls, paths: LoginPaths) -> bool:
        """Called before built-in post-processing is performed."""
        return True

    # noinspection unused-parameter
    @classmethod
    def post_post_process(cls, paths: LoginPaths) -> bool:
        """Called after built-in post-processing has been performed."""
        return True


@staticclass
class ComputeWorkflow(ABC):
    """Handles the portion of a workflow that is run on a compute node.

    Notes
    -----
    There are multiple virtual methods that can be used to hook into various
    stages of the workflow to implement custom logic. These include:

    - ``pre_initialize``
    - ``post_initialize``
    - ``pre_computation``
    - ``post_computation``
    - ``pre_post_process``
    - ``post_post_process``
    """

    # noinspection unused-parameter
    @classmethod
    def pre_initialize(cls, paths: ComputePaths) -> bool:
        """Called before built-in initialization is performed."""
        return True

    # noinspection unused-parameter
    @classmethod
    def post_initialize(cls, paths: ComputePaths) -> bool:
        """Called after built-in initialization has been performed."""
        return True

    # noinspection unused-parameter
    @classmethod
    def pre_computation(cls, paths: ComputePaths) -> bool:
        """Called before Slurm job computations are performed."""
        return True

    # noinspection unused-parameter
    @classmethod
    def post_computation(cls, paths: ComputePaths) -> bool:
        """Called after Slurm job computations have been performed."""
        return True

    # noinspection unused-parameter
    @classmethod
    def pre_post_process(cls, paths: ComputePaths) -> bool:
        """Called before built-in post-processing is performed."""
        return True

    # noinspection unused-parameter
    @classmethod
    def post_post_process(cls, paths: ComputePaths) -> bool:
        """Called after built-in post-processing has been performed."""
        return True


@staticclass
class FullWorkflow(ABC):
    """Abstract class for storing data for a full workflow on a cluster.

    Notes
    -----
    The ``perform_workflow`` method of this class is the main entrypoint for
    entering the cluster utils workflow.
    """

    @classmethod
    @abstractmethod
    def project_name(cls) -> str:
        """Name of project.

        Used as name for project scratch directory, log messages, etc.
        """
        raise NotImplementedError()

    @classmethod
    @abstractmethod
    def login_workflow(cls) -> type[LoginWorkflow]:
        """Custom workflow for handling execution of the login stage."""
        raise NotImplementedError()

    @classmethod
    @abstractmethod
    def compute_workflow(cls) -> type[ComputeWorkflow]:
        """Custom workflow for handling execution of the compute stage."""
        raise NotImplementedError()

    @classmethod
    def perform_workflow(cls, arguments: Iterable[str] | None = None) -> None:
        """Main entrypoint into cluster utils workflow.

        Parameters
        ----------
        arguments
            (Optional) When provided, uses given args instead of
            command line args.
        """

        from cluster_utils import _cluster_runner
        _cluster_runner.run_workflow(cls, arguments)
