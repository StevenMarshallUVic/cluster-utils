"""Classes for storing data used in jobs run on a cluster."""

from __future__ import annotations

import argparse
import logging
import shutil
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from math import ceil
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar, Self, cast

from packaging.version import Version

from cluster_utils import (
    get_cluster_utils_version,
    get_project_dir,
)
from cluster_utils._config import ClusterUtilsConfig
from cluster_utils.utils import ArgParseable, JsonSerializable, staticclass
from cluster_utils.utils.io import sanitize_name
from cluster_utils.utils.slurm import (
    SLURM_MAX_JOBS,
    SlurmMemory,
    get_home_dir,
    get_scratch_dir,
    get_slurm_array_job_index,
    get_slurm_compute_node_dir,
    get_slurm_default_account,
    get_slurm_total_active_jobs,
)
from cluster_utils.utils.venv import get_project_version

logger = logging.getLogger(Path(__file__).name)


class SlurmDependencyType(StrEnum):
    AFTER = "after"
    """After the specified jobs start or are cancelled 
    and 'time' in minutes from job start or cancellation happens, 
    this job can begin execution. If no 'time' is given 
    then there is no delay after start or cancellation."""
    AFTER_ANY = "afterany"
    """This job can begin execution after the specified jobs have terminated. 
    This is the default dependency type."""
    AFTER_BURST_BUFFER = "afterburstbuffer"
    """This job can begin execution after the specified jobs have terminated 
    and any associated burst buffer stage out operations have completed."""
    AFTER_CORR = "aftercorr"
    """A task of this job array can begin execution 
    after the corresponding task ID in the specified job 
    has completed successfully (ran to completion with an exit code of zero). 
    If the specified job is not an array, this is treated the same as afterok.
    """
    AFTER_NOT_OK = "afternotok"
    """This job can begin execution after the specified jobs 
    have terminated in some failed state 
    (non-zero exit code, node failure, timed out, etc). 
    This job must be submitted while the specified job is still active 
    or within MinJobAge seconds after the specified job has ended. 
    If the dependent job ID is not found and is on the same cluster 
    as the job submission, the job is rejected. If the dependent job ID 
    is not found and is on a different cluster from the job submission, 
    the dependency is marked as failed."""
    AFTER_OK = "afterok"
    """This job can begin execution after the specified jobs have 
    successfully executed (ran to completion with an exit code of zero). 
    This job must be submitted while the specified job is still active 
    or within MinJobAge seconds after the specified job has ended. 
    If the dependent job ID is not found and is on the same cluster 
    as the job submission, the job is rejected. If the dependent job ID 
    is not found and is on a different cluster from the job submission, 
    the dependency is marked as failed."""
    SINGLETON = "singleton"
    """This job can begin execution after any previously launched jobs 
    sharing the same job name and user have terminated. 
    In other words, only one job by that name and owned by that user 
    can be running or suspended at any point in time."""


# noinspection incorrect-docstring,shadowing-builtins
def add_argument_to_parser(
        parser: argparse.ArgumentParser,
        group: argparse._ArgumentGroup | None = None,
        prefix: str | None = None,
        *name_or_flags,
        **kwargs,
 ) -> argparse.Action:
    """Wrapper around argparse `add_argument()` method with support for
    the following optional functionality:
    - Add arguments to group
    - Add prefix to each name_or_flag (as long as flag starts with '--')

    For documentation of parameters not listed below,
    see `argparse.ArgumentParser.add_arguments()` method

    Parameters
    ----------
    parser
        Parser to add arguments to.
    group
        Optional argument group to add arguments to.
    prefix
        (Optional) Prefix to prepend to flags.
    """

    target = group if group is not None else parser
    if prefix:
        name_or_flags = [
            n[:2] + prefix + "-" + n[2:] if n.startswith("--")
            else prefix + "-" + n
            for n in name_or_flags
            if (n.startswith("--") or not n.startswith("-"))
        ]

    return target.add_argument(
        *name_or_flags,
        **kwargs
    )


@dataclass(frozen=True)
class SlurmDependency:
    """Dependency for a Slurm job.

    Attributes
    ----------
    dependency_type
        What type of dependency to require.
        See `SlurmDependencyType` for explanations of types.
    job_ids
        Which job IDs this dependency applies to.
    """

    dependency_type: SlurmDependencyType
    job_ids: tuple[int, ...] | None

    def __post_init__(self) -> None:
        if (self.dependency_type == SlurmDependencyType.SINGLETON
                and self.job_ids is not None):
            raise ValueError(
                "`job_ids` not supported for singleton slurm dependency."
            )
        if (self.dependency_type != SlurmDependencyType.SINGLETON
                and self.job_ids is None):
            raise ValueError(
                "`job_ids` required for non-singleton slurm dependency."
            )

    def as_flag_value(self) -> str:
        if self.dependency_type == SlurmDependencyType.SINGLETON:
            return self.dependency_type

        if self.job_ids is None:
            raise ValueError(
                "`job_ids` required for non-singleton slurm dependency."
            )
        return (
            f"{self.dependency_type}:{':'.join([str(j) for j in self.job_ids])}"
        )


@dataclass(frozen=True)
class SlurmDependencies:
    """Dependencies for a Slurm job.

    Attributes
    ----------
    dependencies
        Dependencies.
    require_all_dependencies
        When true, all dependencies must be satisfied.
        Otherwise, any dependency may be satisfied.
    """

    dependencies: tuple[SlurmDependency, ...]
    require_all_dependencies: bool = True

    def as_flag_value(self) -> str:
        """Create slurm dependency flag."""
        sep = "," if self.require_all_dependencies else "?"
        return sep.join([d.as_flag_value() for d in self.dependencies])


@staticclass
class _SlurmJob(ABC):
    """Abstract base class for a job to be run on a Slurm cluster.

    Notes
    -----
    There are multiple virtual methods that can be used to hook into various
    stages of the workflow to implement custom logic. These include:

    - ``pre_initialize``
    - ``post_initialize``
    - ``pre_post_process``
    - ``post_post_process``
    """

    @classmethod
    @abstractmethod
    def job_name(cls) -> str:
        """Name of job. Will be used in file system and logs."""

    @classmethod
    @abstractmethod
    def log_file_name(cls) -> str:
        """Name to use for log file."""

    @classmethod
    @abstractmethod
    def slurm_job_name(cls) -> str:
        """Name of Slurm job. Will be shown in Slurm job displays."""

    @classmethod
    @abstractmethod
    def default_memory(cls) -> str:
        """Default RAM to allocate if an override is not
        provided on the command line.
        """

    @classmethod
    @abstractmethod
    def default_time(cls) -> str:
        """Default runtime to allocate if an override is not
        provided on the command line.
        """

    @classmethod
    @abstractmethod
    def default_cpus_per_task(cls) -> int:
        """Default number of CPUs to allocate if an override is not
        provided on the command line.
        """
        return 1

    @classmethod
    @abstractmethod
    def default_ntasks(cls) -> int:
        """Default number of tasks to allocate if an override is not
        provided on the command line.
        """
        return 1

    @classmethod
    @abstractmethod
    def gpus(cls) -> str | None:
        """Optional type and number of GPUs to allocate.

        The function ``utils.slurm.get_gpus_for_cluster()`` can be helpful
        for finding valid GPUs on cluster to select from.
        """
        return None

    @classmethod
    @abstractmethod
    def arg_prefix(cls) -> str | None:
        """Optional prefix to add to command line arguments for slurm params.

        Helpful when defining more than one SlurmJob in project, allowing
        assignment of custom slurm params to each job type from command line.
        """
        return None

    @classmethod
    @abstractmethod
    def job_dependencies(
            cls,
    ) -> dict[type[ArraySlurmJob | SoloSlurmJob], SlurmDependencyType]:
        """Mapping between jobs that this job depends on and the nature
        of the dependency.
        """
        return {}

    @classmethod
    @abstractmethod
    def require_all_dependencies(cls) -> bool:
        """When true, all dependencies must be satisfied.
        Otherwise, any dependency may be satisfied.
        """
        return True

    @classmethod
    @abstractmethod
    def compute_job_args(cls) -> list[str]:
        """Additional command line arguments to pass to compute job."""
        return []

    # noinspection unused-parameter
    @classmethod
    @abstractmethod
    def perform_computations(cls, paths: ComputePaths) -> bool:
        """Perform computational work for job.

        The ``ComputePaths.ComputeNodePaths.call_function_on_inputs()``
        method can be very helpful here.

        Parameters
        ----------
        paths
            Paths for compute job.

        Returns
        -------
        bool
            Whether computations were performed successfully.
        """
        return True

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
    def pre_post_process(cls, paths: ComputePaths) -> bool:
        """Called before built-in post-processing is performed."""
        return True

    # noinspection unused-parameter
    @classmethod
    def post_post_process(cls, paths: ComputePaths) -> bool:
        """Called after built-in post-processing has been performed."""
        return True


@dataclass(frozen=True)
class ArraySlurmJob(_SlurmJob):
    """A job to be run as an array job on a Slurm cluster.

    Notes
    -----
    There are multiple virtual methods that can be used to hook into various
    stages of the workflow to implement custom logic. These include:

    - ``pre_initialize``
    - ``post_initialize``
    - ``pre_post_process``
    - ``post_post_process``
    """

    @classmethod
    def log_file_name(cls) -> str:
        return f"{cls.job_name()}-%A_%a.log"

    @classmethod
    @abstractmethod
    def default_batch_size(cls) -> int:
        """Default number of inputs to batch together if an override is not
        provided on the command line.
        """
        return 1

    # noinspection unused-parameter
    @classmethod
    @abstractmethod
    def get_missing_output_input_files(cls, paths: LoginPaths) -> list[Path]:
        """Identify all input files that do not have a corresponding output
        file.

        The ``RunPaths.get_missing_output_input_files()`` method can
        be very helpful here.

        Parameters
        ----------
        paths
            Paths for the instance.

        Returns
        -------
        list[Path]
            Paths to input files that need to be run through this job.
        """
        return paths.run_paths.get_missing_output_input_files()


@dataclass(frozen=True)
class SoloSlurmJob(_SlurmJob):
    """A job to be run on its own on a Slurm cluster.

    Notes
    -----
    There are multiple virtual methods that can be used to hook into various
    stages of the workflow to implement custom logic. These include:

    - ``pre_initialize``
    - ``post_initialize``
    - ``pre_post_process``
    - ``post_post_process``
    """

    @classmethod
    def log_file_name(cls) -> str:
        return f"{cls.job_name()}-%A.log"

    # noinspection unused-parameter
    @classmethod
    @abstractmethod
    def is_job_needed(cls, paths: LoginPaths) -> bool:
        """Decide whether job needs to be performed.

        Parameters
        ----------
        paths
            Path for the instance.

        Returns
        -------
        bool
            Whether job should be performed.
        """
        return False

@dataclass(frozen=True)
class SlurmParams(ArgParseable, JsonSerializable):
    """Base class for storing slurm parameters data.

    Attributes
    ----------
    memory
        Amount of memory to allocate for each slurm job.
    time
        Amount of time to allocate for each slurm job.
    cpus_per_task
        How many CPUs to allocate for each slurm job.
    batch_size
        How many inputs to batch into each slurm job.
    gpus
        Amount and type of GPU to allocate for each slurm job.
    """

    DEFAULT_CPUS_PER_TASK = 1
    DEFAULT_NTASKS = 1

    memory: str
    time: str
    cpus_per_task: int = DEFAULT_CPUS_PER_TASK
    ntasks: int = DEFAULT_NTASKS
    batch_size: int | None = None
    gpus: str | None = None

    job: ClassVar[type[_SlurmJob]]

    def build_sbatch_command(
            self,
            paths: LoginPaths,
            wrap_args: list[str],
            dependencies: SlurmDependencies | None = None,
    ) -> list[str | Path] | None:
        """Submit a slurm array job to handle the compute portion of the job.

        Parameters
        ----------
        paths
            Paths for this run.
        wrap_args
            Commands to execute within job.
        dependencies
            Jobs that this job depends on.

        Returns
        -------
        list[str | Path] | None
            List of arguments that can be used to submit a Slurm job
            using sbatch, or None if job should not be submitted.
        """

        if (issubclass(self.job, SoloSlurmJob)
                and not self.job.is_job_needed(paths)):
            return None

        log_file = paths.attempt_paths.get_job_log_file_path(self.job)
        total_cpus = self.ntasks * self.cpus_per_task
        args: list[str | Path] = [
            "sbatch",
            f"--job-name={self.job.slurm_job_name()}",
            f"--account={paths.project_paths.account}",
            "--nodes=1",
            f"--ntasks={self.ntasks}",
            f"--cpus-per-task={self.cpus_per_task}",
            f"--mem-per-cpu={(SlurmMemory(self.memory) / total_cpus).value}",
            f"--time={self.time}",
            f"--output={log_file}",
            f"--error={log_file}",
            "--parsable",
            "--wait",
            f"--wrap={' '.join(wrap_args)}",
        ]

        job_count = 1
        if issubclass(self.job, ArraySlurmJob):
            missing_input_files = self.job.get_missing_output_input_files(paths)
            if not missing_input_files:
                return None

            if self.batch_size is None:
                raise ValueError(
                    f"Cannot submit array job for job without batch size: "
                    f"'{self.job.job_name()}'."
                )

            ArrayJobData.write_array_job_data(
                paths.attempt_paths.get_array_job_data_dir_for_job(self.job),
                missing_input_files,
                self.batch_size,
            )
            max_array_index = ArrayJobData.find_greatest_array_job_index(
                paths.attempt_paths.get_array_job_data_dir_for_job(self.job),
            )
            if max_array_index is None:
                raise ValueError(
                    f"{missing_input_files} inputs remaining "
                    f"but failed to find max array index."
                )

            job_count = max_array_index
            logger.info(
                "Creating array job command for %s inputs "
                "grouped into %s array jobs...",
                len(missing_input_files),
                max_array_index + 1,
            )
            args.append(f"--array=0-{max_array_index}")
        if self.gpus is not None:
            args.append(f"--gpus={self.gpus}")
        if dependencies:
            args.append(f"--dependency={dependencies.as_flag_value()}")

        current_job_count = get_slurm_total_active_jobs()
        expected_job_count = current_job_count + job_count
        # Use 98% of max to allow other jobs to also run
        if expected_job_count > (SLURM_MAX_JOBS * 0.98):
            raise RuntimeError(
                f"Slurm restricts number of queued/running jobs to "
                f"{SLURM_MAX_JOBS}, but {self.job.job_name()} is trying to"
                f"queue {job_count} jobs."
                f"\nTry increasing batch size or splitting into multiple"
                f"smaller runs."
            )

        return args

    @classmethod
    def create_subclass_from_job(cls, job: type[_SlurmJob]) -> type[SlurmParams]:
        return cast(
            type[SlurmParams],
            type(
                job.job_name().title(),
                (cls,),
                {"job": job}
            )
        )

    @classmethod
    def add_arguments(
            cls,
            parser: argparse.ArgumentParser,
            group: argparse._ArgumentGroup | None = None,
            prefix: str | None = None,
    ) -> None:
        group = group or parser.add_argument_group(
            f"{cls.job.job_name().replace("_", " ").title()} "
            "Slurm Parameters",
            "Parameters used for Slurm job submission of "
            f"{cls.job.job_name().replace("_", " ")} job."
        )
        prefix = prefix or cls.job.arg_prefix()
        add_argument_to_parser(
            parser,
            group,
            prefix,
            "--batch-size", "--batch",
            dest="batch_size",
            help="(Optional) How many inputs to batch into each slurm job. "
                 "When not supplied, uses default batch size.",
            type=int,
        )
        add_argument_to_parser(
            parser,
            group,
            prefix,
            "--cpus-per-task", "--cpus",
            dest="cpus_per_task",
            help="(Optional) How many CPUs to allocate for each slurm job. "
                 "Some programs require multiple tasks rather than CPUs. "
                 "See `--ntasks` for details. "
                 "When not supplied, uses default CPU allocation.",
            type=int,
        )
        add_argument_to_parser(
            parser,
            group,
            prefix,
            "--memory", "--mem",
            dest="memory",
            help="(Optional) Amount of memory to allocate for each slurm job. "
                 "When not supplied, uses default memory allocation.",
            type=str,
        )
        add_argument_to_parser(
            parser,
            group,
            prefix,
            "--ntasks",
            dest="ntasks",
            help="(Optional) Number of tasks to allocate for each slurm job. "
                 "Some programs require multiple CPUs rather than tasks. "
                 "See `--cpus-per-task` for details. "
                 "When not supplied, uses default task allocation.",
            type=int,
        )
        add_argument_to_parser(
            parser,
            group,
            prefix,
            "--time",
            dest="time",
            help="(Optional) Amount of time to allocate for each slurm job. "
                 "When not supplied, uses default time allocation.",
            type=str,
        )

    @classmethod
    def from_args(
            cls,
            args: argparse.Namespace,
            **fallbacks: Any,
    ) -> Self:
        fallbacks.setdefault("memory", cls.job.default_memory())
        fallbacks.setdefault("time", cls.job.default_time())
        fallbacks.setdefault("cpus_per_task", cls.job.default_cpus_per_task())
        fallbacks.setdefault("ntasks", cls.job.default_ntasks())
        fallbacks.setdefault("gpus", cls.job.gpus())

        if issubclass(cls.job, ArraySlurmJob):
            fallbacks.setdefault("batch_size", cls.job.default_batch_size())

        arg_parseable: ArgParseable = super()
        return arg_parseable.from_args(
            args,
            **fallbacks,
        )


@dataclass(frozen=True)
class AttemptMetadata(JsonSerializable):
    """Metadata for an attempt of a run.

    Attributes
    ----------
    cluster_utils_version
        Version of this package that was used for the attempt.
    project_version
        Version of the project using this package that was used for the attempt.
    additional_versions
        Any additional versions relevant to the program.
    start_time
        The datetime that this attempt was started at.
    """

    project_version: Version
    cluster_utils_version: Version = field(
        default_factory=get_cluster_utils_version
    )
    additional_versions: MappingProxyType[str, str] = field(
        default_factory=lambda: MappingProxyType({})
    )
    start_time: datetime = field(default_factory=datetime.now)

    # noinspection unreachable-code
    def __post_init__(self):
        if isinstance(self.additional_versions, dict):
            object.__setattr__(
                self, "additional_versions",
                MappingProxyType(dict(self.additional_versions))
            )

        # Truncate microseconds
        object.__setattr__(
            self, "start_time",
            self.start_time.replace(microsecond=0)
        )

    @classmethod
    def from_config(cls, config: ClusterUtilsConfig, project_dir: Path) -> Self:
        return cls(
            project_version=get_project_version(project_dir),
            additional_versions=config.general_config.additional_versions,
        )


@dataclass(frozen=True)
class RunMetadata(JsonSerializable):
    cluster_utils_version_start: Version
    cluster_utils_version_end: Version
    project_version_start: Version
    project_version_end: Version
    additional_versions_start: MappingProxyType[str, str]
    additional_versions_end: MappingProxyType[str, str]
    start_time: datetime
    end_time: datetime

    @property
    def is_cluster_utils_version_constant(self) -> bool:
        """Whether the same version of ClusterUtils was used across
        all attempts."""
        return self.cluster_utils_version_start == self.cluster_utils_version_end

    @property
    def is_project_version_constant(self) -> bool:
        """Whether the same version of the project was used across
        all attempts."""
        return self.project_version_start == self.project_version_end

    @property
    def additional_versions_names(self):
        start_names = set(self.additional_versions_start.keys())
        end_names = set(self.additional_versions_end.keys())
        if len(start_names.symmetric_difference(end_names)) > 0:
            raise KeyError(
                "Additional versions should have identical keys "
                f"between start and end. Got:"
                f"\n\tStart: {sorted(start_names)}"
                f"\n\tEnd: {sorted(end_names)}"
            )

        return sorted(start_names)

    @property
    def is_additional_versions_constant(self) -> bool:
        """Whether the same version of all additional versions was used across
        all attempts."""

        for name in self.additional_versions_names:
            if self.additional_versions_start[name] != self.additional_versions_end[name]:
                return False

        return True

    def to_human_readable_dict(self) -> dict[str, Any]:
        cluster_utils_version = {
            "start": str(self.cluster_utils_version_start),
            "end": str(self.cluster_utils_version_end),
        } if (self.cluster_utils_version_start
              != self.cluster_utils_version_end) \
            else str(self.cluster_utils_version_end)

        project_version = {
            "start": str(self.project_version_start),
            "end": str(self.project_version_end),
        } if (self.project_version_start
              != self.project_version_end) \
            else str(self.project_version_end)

        return {
            "start_time": self.start_time.isoformat(),
            "end_time": self.end_time.isoformat(),
            "cluster_utils_version": cluster_utils_version,
            "project_version": project_version,
            **{
                name: {
                    "start": self.additional_versions_start[name],
                    "end": self.additional_versions_end[name],
                } if self.additional_versions_start[name]
                     != self.additional_versions_end[name]
                else str(self.additional_versions_end[name])
                for name in self.additional_versions_names
            }
        }

    @classmethod
    def from_attempt_metadatas(
            cls,
            metadatas: Iterable[AttemptMetadata]
    ) -> Self:
        """Create instance from attempt metadatas."""

        cluster_versions = {m.cluster_utils_version for m in metadatas}
        project_versions = {m.project_version for m in metadatas}
        additional_versions: dict[str, set[str]] = {}
        for metadata in metadatas:
            for name, version in metadata.additional_versions.items():
                additional_versions.setdefault(name, set()).add(version)

        additional_versions_start: dict[str, str] = {}
        additional_versions_end: dict[str, str] = {}
        for name, versions in additional_versions.items():
            additional_versions_start[name] = min(versions)
            additional_versions_end[name] = max(versions)

        return cls(
            cluster_utils_version_start=min(cluster_versions),
            cluster_utils_version_end=max(cluster_versions),
            project_version_start=min(project_versions),
            project_version_end=max(project_versions),
            additional_versions_start=MappingProxyType(
                additional_versions_start
            ),
            additional_versions_end=MappingProxyType(
                additional_versions_end
            ),
            start_time=min([m.start_time for m in metadatas]),
            end_time=datetime.now().replace(microsecond=0),
        )


@dataclass(frozen=True)
class ProjectPaths(ArgParseable, JsonSerializable):
    """Paths for the project.

    Attributes
    ----------
    account
        Digital Research Alliance of Canada account to charge Slurm usage to.
    project_name
        Name of the project.
    project_dir
        Path to root directory of project.
    scratch_dir
        Path to root directory of scratch file system for a user.
    home_dir
        Path to root directory of home file system for a user.
    """

    account: str
    project_name: str
    project_dir: Path
    scratch_dir: Path
    home_dir: Path

    def __post_init__(self):
        # Resolve paths
        object.__setattr__(self, "project_dir", self.project_dir.resolve())
        object.__setattr__(self, "scratch_dir", self.scratch_dir.resolve())
        object.__setattr__(self, "home_dir", self.home_dir.resolve())

    @property
    def pyproject_toml(self) -> Path:
        """TOML file containing configuration options for project."""
        return self.project_dir / "pyproject.toml"

    @property
    def src_dir(self) -> Path:
        """Source directory of project."""
        return self.project_dir / "src"

    @property
    def scratch_project_dir(self) -> Path:
        """Root directory where project files will be saved on the scratch file
        system."""
        return self.scratch_dir / self.project_name

    @property
    def runs_root_dir(self) -> Path:
        """Root directory where runs will be saved."""
        return self.scratch_project_dir / "runs"

    @property
    def home_cache_dir(self) -> Path:
        return self.home_dir / ".cache"

    @classmethod
    def add_arguments(
            cls,
            parser: argparse.ArgumentParser,
            group: argparse._ArgumentGroup | None = None,
            prefix: str | None = None,
    ) -> None:
        group = group or parser.add_argument_group(
            "Project Paths",
            "Paths for this project.",
        )
        add_argument_to_parser(
            parser,
            group,
            prefix,
            "--account",
            help="(Optional) Digital Research Alliance of Canada account to "
                 "charge usage to. "
                 "When not supplied, attempts to find value "
                 "in pyproject.toml or environment.",
            type=str,
        )
        add_argument_to_parser(
            parser,
            group,
            prefix,
            "--project-dir",
            dest="project_dir",
            help="(Optional) Path to project directory. "
                 "When not supplied, inferred from relative file structure.",
            type=Path,
            default=get_project_dir(),
        )
        add_argument_to_parser(
            parser,
            group,
            prefix,
            "--scratch-dir",
            dest="scratch_dir",
            help="(Optional) Path to scratch directory on cluster. "
                 "When not supplied, retrieved from environment.",
            type=Path,
            default=get_scratch_dir(),
        )
        add_argument_to_parser(
            parser,
            group,
            prefix,
            "--home-dir",
            dest="home_dir",
            help="(Optional) Path to home directory on cluster. "
                 "When not supplied, retrieved from environment.",
            type=Path,
            default=get_home_dir(),
        )

    @classmethod
    def from_custom_args(
            cls,
            args: argparse.Namespace,
            **fallbacks: Any,
    ) -> Self:
        if not args.scratch_dir:
            raise argparse.ArgumentError(
                None,
                "Could not find scratch directory in "
                "environment. '--scratch-dir' flag must be provided."
            )

        if not args.home_dir:
            raise argparse.ArgumentError(
                None,
                "Could not find home directory in environment. "
                "'--home-dir' flag must be provided."
            )

        account: str | None = getattr(args, "account", None)

        # Use value from pyproject.toml
        if not account:
            # Create placeholder instance to allow access to paths
            tmp = cls.from_args(args, account="PLACEHOLDER", **fallbacks)
            config = ClusterUtilsConfig.from_toml(tmp.pyproject_toml)
            account = config.general_config.default_account

        # Try getting account from environment variable
        if not account:
            account = get_slurm_default_account()

        if not account:
            raise RuntimeError(
                "Account file not found. "
                "'--account' flag must be provided."
            )

        return cls.from_args(args, account=account, **fallbacks)


@dataclass(frozen=True)
class RunPaths(ArgParseable, JsonSerializable):
    """Paths of a run.

    Attributes
    ----------
    run_name
        Name of the current run.
    run_dir
        Path to root directory of the current run.
    input_path
        Path to input to perform run on.
    """

    run_name: str
    run_dir: Path
    input_path: Path | None = None

    SLURM_PARAMS_JSON_SUFFIX = "_slurm_params.json"

    def __post_init__(self):
        # Resolve paths
        object.__setattr__(self, "run_dir", self.run_dir.resolve())

        if self.input_path:
            object.__setattr__(self, "input_path", self.input_path.resolve())

    @property
    def input_dir(self) -> Path:
        """Directory containing input files for the current run."""
        return self.run_dir / "input"

    @property
    def output_dir(self) -> Path:
        """Directory where output for the current run will be saved."""
        return self.run_dir / "output"

    @property
    def results_dir(self) -> Path:
        """Directory where results for the current run will be saved."""
        return self.run_dir / f"{self.run_name}-results"

    @property
    def run_metadata_results_json(self) -> Path:
        """JSON file containing metadata for the entire run."""
        return self.results_dir / "run_metadata.json"

    @property
    def params_dir(self) -> Path:
        """Directory where parameters for the current run will be saved."""
        return self.run_dir / ".params"

    @property
    def project_paths_json(self) -> Path:
        """JSON file to write project path data for the current run to."""
        return self.params_dir / "project_paths.json"

    @property
    def run_paths_json(self) -> Path:
        """JSON file to write run path data for the current run to."""
        return self.params_dir / "run_paths.json"

    @property
    def cluster_utils_wheelhouse(self) -> Path:
        return self.params_dir / "cluster_utils_wheelhouse"

    @property
    def attempts_dir(self) -> Path:
        """Root directory where attempts for the current run will be saved."""
        return self.run_dir / "attempts"

    def build_slurm_params_json_path(self, job_name: str) -> Path:
        """JSON file to write slurm parameters for the current run to."""

        return (self.params_dir /
                (sanitize_name(job_name) + self.SLURM_PARAMS_JSON_SUFFIX))

    def get_output_dir_for_job(self, job: type[_SlurmJob]) -> Path:
        return self.output_dir / job.job_name()

    def initialize_run_dir(self) -> None:
        """Initialize run directory."""

        logger.debug("Initializing run directory...")
        self.run_dir.mkdir(parents=True, exist_ok=True)
        logger.debug("Run directory initialized!")

    @staticmethod
    def _get_stem_of_path_with_features(
            path: Path,
            name_suffix: str | None = None,
            file_extension: str | None = None
    ) -> str | None:
        """Get the stem of a path that has the specified name suffix and
        file extension, with these features removed.

        Parameters
        ----------
        path
            Path to get stem of.
        name_suffix
            (Optional) Expected suffix at end of file name but before first
            file extension.
        file_extension
            (Optional) Expected file extension.
            Treats outputs as directories if None (default).

        Returns
        -------
        str | None
            Stem of path with name suffix and file extension removed,
            or None if path doesn't have expected name suffix or file extension.
        """

        if file_extension:
            if not path.is_file():
                return None

            core_name = path.stem \
                if len(path.suffixes) == 0 \
                else path.name.split(path.suffixes[0])[0]

            if path.name.removeprefix(core_name) != file_extension:
                return None
        else:
            if not path.is_dir():
                return None

            core_name = path.stem

        if name_suffix and not core_name.endswith(name_suffix):
            return None

        if name_suffix:
            core_name = core_name.removesuffix(name_suffix)

        return core_name

    def get_missing_output_input_files(
            self,
            input_dir: Path | None = None,
            input_name_suffix: str | None = None,
            input_file_extension: str | None = None,
            output_dir: Path | None = None,
            output_name_suffix: str | None = None,
            output_file_extension: str | None = None,
    ) -> list[Path]:
        """Get paths to input files that have not been processed yet.

        Parameters
        ----------
        input_dir
            (Optional) Path to input directory.
            When not supplied, defaults to root input directory for the run.
        input_name_suffix
            (Optional) Suffix at the end of an input file's name,
            but before the first file extension, if any.
        input_file_extension
            (Optional) Extension of input files.
            Treats inputs as directories if None (default).
        output_dir
            (Optional) Path to output directory.
            When not supplied, defaults to root output directory for the run.
        output_name_suffix
            (Optional) Suffix at the end of an output file's name,
            but before the first file extension, if any.
        output_file_extension
            (Optional) Extension of output files.
            Treats outputs as directories if None (default).

        Returns
        -------
        list[Path]
            Paths to input files that do not currently have results.
        """

        if input_dir is None:
            input_dir = self.input_dir
        if output_dir is None:
            output_dir = self.output_dir

        completed_ids = []
        if output_dir.is_dir():
            for output_path in sorted(output_dir.iterdir()):
                output_id = self._get_stem_of_path_with_features(
                    output_path,
                    output_name_suffix,
                    output_file_extension
                )
                if output_id is not None:
                    completed_ids.append(output_id)

        incomplete_paths = []
        for input_path in sorted(input_dir.iterdir()):
            input_id = self._get_stem_of_path_with_features(
                input_path,
                input_name_suffix,
                input_file_extension
            )
            if input_id not in completed_ids:
                incomplete_paths.append(input_path)

        return sorted(incomplete_paths)

    def initialize_output_dir(self) -> None:
        """Create output directory."""

        logger.debug("Initializing output directory...")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        logger.debug("Output directory initialized!")

    @staticmethod
    def generate_run_name(
            runs_root_dir: Path,
            input_path: Path,
            custom_run_name: str | None = None
    ) -> str:
        """Generate unique run name.
        Appends the current datetime to the generated run name if a run with
        that name already exists.

        Parameters
        ----------
        runs_root_dir
            Root directory where runs are saved.
        input_path
            Path to input for this run.
        custom_run_name
            Custom name to use for run.

        Returns
        -------
        str
            Unique run name.

        Raises
        ------
        IsADirectoryError
            If run directory with datetime appended already exists.
        """

        run_name = input_path.stem \
            if custom_run_name is None else custom_run_name
        run_dir = runs_root_dir / run_name
        if run_dir.is_dir():
            logger.warning(f"Run directory already exists at '{run_dir}'. "
                           f"Adding datetime to run name.")
            run_name = f"{run_name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            run_dir = runs_root_dir / run_name
            if run_dir.is_dir():
                raise IsADirectoryError(
                    f"Run directory already exists at '{run_dir}'."
                )

        return run_name

    @classmethod
    def add_arguments(
            cls,
            parser: argparse.ArgumentParser,
            group: argparse._ArgumentGroup | None = None,
            prefix: str | None = None,
    ) -> None:
        group = group or parser.add_argument_group(
            "Run Paths",
            "Paths for a run.",
        )
        input_or_run_group = group.add_mutually_exclusive_group(required=True)
        add_argument_to_parser(
            parser,
            input_or_run_group,
            prefix,
            "-i", "--input-path",
            dest="input_path",
            help="Path to input(s). "
                 "See README.md for explanation of valid inputs. "
                 "Mutually exclusive with `--run-dir`.",
            type=Path,
        )
        add_argument_to_parser(
            parser,
            input_or_run_group,
            prefix,
            "-r", "--run-dir",
            dest="run_dir",
            help="Path to directory where previous run was created. "
                 "Allows performing multiple attempts for one input dataset. "
                 "Mutually exclusive with `--input-path`.",
            type=Path,
        )
        add_argument_to_parser(
            parser,
            group,
            prefix,
            "--run-name",
            dest="run_name",
            help="(Optional) Custom name to use for new run. "
                 "When not supplied, infers name from input. "
                 "Only valid when '--input-path' is supplied.",
            type=str,
        )

    @classmethod
    def from_previous_run_dir(
            cls,
            args: argparse.Namespace,
            run_dir: Path,
            **fallbacks: Any
    ) -> Self:
        """Create instance populated using data from a previous run.

        Parameters
        ----------
        args
            Command line arguments to extract data from.
        run_dir
            Path to directory of run to extract data from.
        fallbacks
            Keyword arguments of fallbacks to use if arguments are not provided.
        """

        run_dir = run_dir.resolve()
        fallbacks["run_name"] = run_dir.stem

        arg_parseable: ArgParseable = super()
        return arg_parseable.from_args(
            args,
            **fallbacks,
        )

    @classmethod
    def from_input(
            cls,
            args: argparse.Namespace,
            input_path: Path,
            runs_root_dir: Path,
            **fallbacks: Any,
    ) -> Self:
        """Create instance populated using data from an input path.

        Parameters
        ----------
        args
            Command line arguments to extract data from.
        input_path
            Path to input to use for run creation.
        runs_root_dir
            Root directory where data for runs are stored.
        fallbacks
            Keyword arguments of fallbacks to use if arguments are not provided.
        """

        run_name = cls.generate_run_name(
            runs_root_dir,
            input_path,
            getattr(args, "run_name", None),
        )
        args.run_name = run_name
        fallbacks["run_name"] = run_name
        fallbacks["run_dir"] = runs_root_dir / run_name

        arg_parseable: ArgParseable = super()
        return arg_parseable.from_args(
            args,
            **fallbacks,
        )

    @classmethod
    def from_custom_args(
            cls,
            args: argparse.Namespace,
            runs_root_dir: Path,
            **fallbacks: Any,
    ) -> Self:
        run_dir: Path | None = getattr(args, "run_dir", None)
        input_path: Path | None = getattr(args, "input_path", None)

        if (run_dir is None) == (input_path is None):
            raise argparse.ArgumentError(
                None,
                "Must supply exactly one of "
                "'--run-dir' or '--input-path'."
            )

        if run_dir is not None:
            if args.run_name:
                raise argparse.ArgumentError(
                    None,
                    "Cannot use '--run-name' "
                    "when '--run-dir' is supplied."
                )
            if not run_dir.is_dir():
                raise argparse.ArgumentError(
                    None,
                    "Path passed with '--run-dir' must be a path to a "
                    "run that was already created. "
                    "Use '--input-path' to create run."
                )
            return cls.from_previous_run_dir(args, run_dir, **fallbacks)

        if input_path is not None:
            return cls.from_input(args, input_path, runs_root_dir, **fallbacks)

        raise ValueError(
            "Unexpected values for command line arguments. "
            f"'run-dir': {run_dir}, 'input-path': {input_path}."
        )


@dataclass(frozen=True)
class AttemptPaths(JsonSerializable):
    """Paths for a run attempt.

    Attributes
    ----------
    attempt_index
        1-based index of the current attempt.
    attempt_dir
        Directory of current attempt.
    """

    attempt_index: int
    attempt_dir: Path

    ATTEMPT_DIR_PREFIX = "attempt_"

    @property
    def metadata_json(self):
        """JSON file holding metadata for this attempt."""
        return self.attempt_dir / "attempt_metadata.json"

    @property
    def logs_dir(self) -> Path:
        """Directory where log files will be written to for this attempt."""
        return self.attempt_dir / "logs"

    @property
    def login_background_log_file(self) -> Path:
        """Log file where background logging will be written to."""
        return self.logs_dir / "login.log"

    @property
    def array_job_data_root_dir(self) -> Path:
        """Directory of array job data for the current attempt."""
        return self.attempt_dir / "array_job_data"

    def get_array_job_data_dir_for_job(self, job: type[_SlurmJob]) -> Path:
        return self.array_job_data_root_dir / job.job_name()

    def get_job_log_file_path(self, job: type[_SlurmJob]) -> Path:
        return self.logs_dir / job.log_file_name()

    def initialize_attempt_dir(self) -> None:
        """Initialize current attempt directory."""

        logger.debug("Initializing attempt directory...")
        self.attempt_dir.mkdir(parents=True)
        self.logs_dir.mkdir(parents=True)
        logger.debug("Attempt directory initialized!")

    def generate_metadata_json(self, metadata: AttemptMetadata) -> None:
        """Create JSON for storing metadata for

        Parameters
        ----------
        metadata
            Metadata to write JSON for.
        """

        if self.metadata_json.is_file():
            raise FileExistsError(
                f"Attempt metadata file already exists at "
                f"'{self.metadata_json}'."
            )

        metadata.to_json(self.metadata_json, indent=2)

    @classmethod
    def calculate_next_attempt_index(cls, attempts_dir: Path) -> int:
        """Calculate the next attempt index based on the names of directories
        already found in `attempts_dir`.

        Parameters
        ----------
        attempts_dir
            Root directory where attempts for a run are saved.

        Returns
        -------
        int
            Next attempt index.
        """

        if not attempts_dir.is_dir():
            return 1

        return max([
            int(d.stem.removeprefix(cls.ATTEMPT_DIR_PREFIX))
            for d in attempts_dir.iterdir()
            if d.is_dir() and d.stem.startswith(cls.ATTEMPT_DIR_PREFIX)
        ], default=0) + 1

    @classmethod
    def from_attempt_index(
            cls,
            attempts_root_dir: Path,
            attempt_index: int
    ) -> Self:
        attempt_dir_name = f"{cls.ATTEMPT_DIR_PREFIX}{attempt_index}"
        return cls(
            attempt_index=attempt_index,
            attempt_dir=attempts_root_dir / attempt_dir_name,
        )

    @classmethod
    def from_next_attempt_dir(cls, attempts_root_dir: Path) -> Self:
        return cls.from_attempt_index(
            attempts_root_dir,
            cls.calculate_next_attempt_index(attempts_root_dir),
        )


@dataclass(frozen=True)
class LoginPaths(ArgParseable, JsonSerializable):
    """Paths used in a run.

    Attributes
    ----------
    project_paths
        Paths for a project.
    run_paths
        Paths for a run.
    attempt_paths
        Paths for an attempt of a run.
    """

    project_paths: ProjectPaths
    run_paths: RunPaths
    attempt_paths: AttemptPaths

    @property
    def attempt_metadatas(self) -> list[AttemptMetadata]:
        """Metadata for all attempts."""

        metadatas: list[AttemptMetadata] = []
        for attempt_index in range(1, self.attempt_paths.attempt_index + 1):
            a_paths = AttemptPaths.from_attempt_index(
                self.run_paths.attempts_dir,
                attempt_index,
            )
            metadatas.append(AttemptMetadata.from_json(a_paths.metadata_json))

        return metadatas

    @property
    def run_metadata(self) -> RunMetadata:
        return RunMetadata.from_attempt_metadatas(self.attempt_metadatas)

    @property
    def is_first_attempt(self):
        return self.attempt_paths.attempt_index == 1

    def initialize_run(self) -> None:
        """Perform run file structure initialization.

        Built-in run initialization includes:
            - Run directory creation
            - Attempt directory creation
            - Output directory creation
            - Attempt metadata JSON creation
        """

        logger.debug("Initializing run...")
        self.run_paths.initialize_run_dir()
        self.run_paths.initialize_output_dir()
        self.attempt_paths.initialize_attempt_dir()
        self.attempt_paths.generate_metadata_json(
            AttemptMetadata.from_config(
                ClusterUtilsConfig.from_toml(self.project_paths.pyproject_toml),
                self.project_paths.project_dir,
            ),
        )
        logger.debug("Run initialized!")

    @staticmethod
    def compress_and_delete_dir(
            compress_dir: Path,
            fmt: str = "zip"
    ) -> Path | None:
        """Compress a directory and then delete the uncompressed directory.

        Parameters
        ----------
        compress_dir
            Directory to compress.
        fmt
            Format to compress to.
            See `shutil.make_archive()` for format options.

        Returns
        -------
        Path
            Path to compressed file.
        """

        shutil.make_archive(
            base_name=str(compress_dir.with_suffix("")),
            format=fmt,
            root_dir=compress_dir,
        )
        zip_path = compress_dir.with_suffix(f".{fmt}")
        if zip_path.is_file():
            shutil.rmtree(compress_dir)
        else:
            logger.warning(f"Could not find {fmt} file at '{zip_path}'.")
            return None

        return zip_path

    @classmethod
    def add_arguments(
            cls,
            parser: argparse.ArgumentParser,
            group: argparse._ArgumentGroup | None = None,
            prefix: str | None = None,
    ) -> None:
        RunPaths.add_arguments(parser, group, prefix)
        ProjectPaths.add_arguments(parser, group, prefix)

    @classmethod
    def from_custom_args(
            cls,
            args: argparse.Namespace,
            project_name: str,
            **fallbacks: Any
    ) -> Self:
        project_paths = ProjectPaths.from_custom_args(
            args,
            project_name=project_name,
            **fallbacks
        )
        run_paths = RunPaths.from_custom_args(
            args,
            project_paths.runs_root_dir,
            **fallbacks
        )
        attempt_paths = AttemptPaths.from_next_attempt_dir(
            run_paths.attempts_dir
        )
        return cls(project_paths, run_paths, attempt_paths)


@dataclass(frozen=True)
class ComputeNodePaths:
    compute_dir: Path

    @property
    def input_dir(self) -> Path:
        """Path to input directory on the compute node."""
        return self.compute_dir / "input"

    @property
    def inputs(self) -> list[Path]:
        return sorted(self.input_dir.iterdir())

    @property
    def output_dir(self) -> Path:
        """Path to output directory on the compute node."""
        return self.compute_dir / "output"

    def call_function_on_inputs(
            self,
            func: Callable[[Path, ...], Any],
            log_name: str | None = None,
            **kwargs,
    ) -> None:
        """Helper method for calling a function on all inputs for compute job.

        Parameters
        ----------
        func
            Function to call for each input. Path to input file will be passed
            to the function.
        log_name
            Optional name to use in log message. Logging skipped if not
            provided.
        kwargs
            Keyword arguments to pass to `func`.
        """

        inputs = self.inputs
        for input_index, input_file in enumerate(inputs, start=1):
            if log_name:
                logger.info(f"Performing {log_name} on {input_file.stem} "
                            f"({input_index}/{len(inputs)})...")
            func(input_file, **kwargs)


@dataclass(frozen=True)
class ComputePaths:
    login_paths: LoginPaths
    compute_node_paths: ComputeNodePaths


@dataclass(frozen=True)
class ArrayJobData(JsonSerializable):
    """Base class for storing data for an array job.

    Attributes
    ----------
    array_job_index
        Index of current array job.
    input_paths
        Paths to inputs to process in job.
    """

    array_job_index: int
    input_paths: tuple[Path, ...]

    @staticmethod
    def find_greatest_array_job_index(array_job_data_dir: Path) -> int | None:
        """Find the greatest array job index in a directory.

        Parameters
        ----------
        array_job_data_dir
            Directory containing array job data.

        Returns
        -------
        int
            Greatest array job index.
        """

        return max(
            [int(file.stem) for file in array_job_data_dir.glob("*.json")],
            default=None,
        )

    @staticmethod
    def build_json_path(array_job_data_dir: Path, array_job_index: int) -> Path:
        """Build array job data JSON path.

        Parameters
        ----------
        array_job_data_dir
            Directory containing array job data.
        array_job_index
            Index of array job.

        Returns
        -------
            Path to array job data JSON.
        """

        return array_job_data_dir / f"{array_job_index}.json"

    @staticmethod
    def calculate_job_count(input_paths: list[Path], batch_size: int) -> int:
        """Calculate the number of jobs that will be needed to to process all
        inputs split among jobs of size `batch_size`.

        Parameters
        ----------
        input_paths
            Inputs to process.
        batch_size
            Number of inputs to batch together into each job.

        Returns
        -------
        int
            Number of jobs that will be needed to process all inputs.
        """

        return ceil(len(input_paths) / batch_size)

    @classmethod
    def write_array_job_data(
            cls,
            array_job_data_dir: Path,
            input_paths: list[Path],
            batch_size: int,
    ) -> list[Path]:
        """Write array job data JSON files.

        Parameters
        ----------
        array_job_data_dir
            Directory to write array job data to.
        input_paths
            Inputs to batch together into array jobs.
        batch_size
            Number of inputs to batch together into each job.

        Returns
        -------
        list[Path]
            Paths to array job data JSON files.
        """

        if batch_size < 1:
            raise ValueError(
                f"`batch_size` must be at least 1. Got value: {batch_size}."
            )

        # Populate job array data directory
        array_job_data_jsons = []
        for array_job_index in range(
                cls.calculate_job_count(input_paths, batch_size)
        ):
            array_job_data_dir.mkdir(parents=True, exist_ok=True)

            job_data = cls(
                array_job_index=array_job_index,
                input_paths=tuple(input_paths[
                    (array_job_index * batch_size)
                    :min(
                        ((array_job_index + 1) * batch_size),
                        len(input_paths)
                    )
                ]),
            )

            json_path = cls.build_json_path(
                array_job_data_dir,
                array_job_index
            )
            job_data.to_json(json_path)
            array_job_data_jsons.append(json_path)
        return array_job_data_jsons


@dataclass(frozen=True)
class ArrayJobInstanceParams(ArgParseable):
    """Base class for storing data about an array job instance.

    Attributes
    ----------
    compute_dir
        Path to root directory of compute node.
    run_paths_json
        Path to JSON file with path data for run.
    array_job_index
        Index of array job.
    """

    compute_dir: Path
    run_paths_json: Path
    attempt_index: int
    array_job_index: int | None = None

    def __post_init__(self):
        # Resolve paths
        object.__setattr__(self, "compute_dir", self.compute_dir.resolve())
        object.__setattr__(
            self,
            "run_paths_json",
            self.run_paths_json.resolve()
        )

    @classmethod
    def add_arguments(
            cls,
            parser: argparse.ArgumentParser,
            group: argparse._ArgumentGroup | None = None,
            prefix: str | None = None,
    ) -> None:
        group = group or parser.add_argument_group(
            "Array Job Parameters",
            "Parameters used in the array job stage.",
        )
        add_argument_to_parser(
            parser,
            group,
            prefix,
            "--attempt-index",
            dest="attempt_index",
            help="1-based index of current attempt for run.",
            required=True,
            type=int,
        )
        add_argument_to_parser(
            parser,
            group,
            prefix,
            "--run-paths-json",
            dest="run_paths_json",
            help="Path to JSON file containing paths for run.",
            required=True,
            type=Path,
        )
        add_argument_to_parser(
            parser,
            group,
            prefix,
            "--compute-dir",
            dest="compute_dir",
            help="(Optional) Path to directory allocated for slurm job. "
                 "When not provided, attempts to use environment variable.",
            type=Path,
            default=get_slurm_compute_node_dir(),
        )
        add_argument_to_parser(
            parser,
            group,
            prefix,
            "--array-job-index",
            dest="array_job_index",
            help="(Optional) 0-based index of array job instance. "
                 "When not provided, attempts to use environment variable.",
            type=int,
            default=get_slurm_array_job_index(),
        )
