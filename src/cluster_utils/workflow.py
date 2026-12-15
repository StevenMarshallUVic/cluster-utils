"""Classes for running jobs on a cluster."""
# TODO: Add documentation to all methods, classes, etc.

from abc import ABC, abstractmethod
from collections.abc import Iterable
from pathlib import Path

from cluster_utils.data import ComputePaths, LoginPaths, RunPaths, SlurmJob
from cluster_utils.utils import ArgParseable, staticclass


@staticclass
class LoginWorkflow(ABC):
    @classmethod
    @abstractmethod
    def jobs(cls) -> list[type[SlurmJob]]:
        """Jobs to run. Jobs are submitted in this order."""
        raise NotImplementedError()

    @classmethod
    @abstractmethod
    def argument_sources(cls) -> list[type[ArgParseable]]:
        """Custom command line argument sources."""
        return []

    # noinspection unused-parameter
    @classmethod
    @abstractmethod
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
    @abstractmethod
    def pre_initialize(cls, paths: LoginPaths) -> bool:
        return True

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

    # noinspection unused-parameter
    @classmethod
    @abstractmethod
    def post_initialize(cls, paths: LoginPaths) -> bool:
        return True

    # noinspection unused-parameter
    @classmethod
    @abstractmethod
    def pre_job_submission(cls, paths: LoginPaths) -> bool:
        return True

    # noinspection unused-parameter
    @classmethod
    @abstractmethod
    def post_job_submission(cls, paths: LoginPaths) -> bool:
        return True

    # noinspection unused-parameter
    @classmethod
    @abstractmethod
    def pre_post_process(cls, paths: LoginPaths) -> bool:
        return True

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
    @abstractmethod
    def post_post_process(cls, paths: LoginPaths) -> bool:
        return True


@staticclass
class ComputeWorkflow(ABC):
    # noinspection unused-parameter
    @classmethod
    @abstractmethod
    def pre_initialize(cls, paths: ComputePaths) -> bool:
        return True

    # noinspection unused-parameter
    @classmethod
    @abstractmethod
    def post_initialize(cls, paths: ComputePaths) -> bool:
        return True

    # noinspection unused-parameter
    @classmethod
    @abstractmethod
    def pre_computation(cls, paths: ComputePaths) -> bool:
        return True

    # noinspection unused-parameter
    @classmethod
    @abstractmethod
    def post_computation(cls, paths: ComputePaths) -> bool:
        return True

    # noinspection unused-parameter
    @classmethod
    @abstractmethod
    def pre_post_process(cls, paths: ComputePaths) -> bool:
        return True

    # noinspection unused-parameter
    @classmethod
    @abstractmethod
    def post_post_process(cls, paths: ComputePaths) -> bool:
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
        pass

    @classmethod
    @abstractmethod
    def login_workflow(cls) -> type[LoginWorkflow]:
        pass

    @classmethod
    @abstractmethod
    def compute_workflow(cls) -> type[ComputeWorkflow]:
        pass

    @classmethod
    def perform_workflow(cls, arguments: Iterable[str] | None = None):
        """Main entrypoint into cluster utils workflow."""

        from cluster_utils import _cluster_runner
        _cluster_runner.run_workflow(cls, arguments)
