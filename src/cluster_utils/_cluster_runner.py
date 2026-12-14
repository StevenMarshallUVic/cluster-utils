import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from logging import FileHandler, StreamHandler
from pathlib import Path
from typing import Any, ClassVar, Self

from cluster_utils import (
    CLUSTER_UTILS_PACKAGE_URL,
    SLURM_JOB_NAME_ENV_VAR,
    SLURM_TMP_DIR_ENV_VAR,
)
from cluster_utils._config import (
    WORKFLOW_SCRIPT_TOML_FIELD_NAME,
    ClusterUtilsConfig,
)
from cluster_utils._paths import ComputePaths as CliComputePaths
from cluster_utils._paths import ProjectPaths as CliProjectPaths
from cluster_utils.data import (
    ArrayJobData,
    ArrayJobInstanceParams,
    AttemptMetadata,
    AttemptPaths,
    ComputeNodePaths,
    ComputePaths,
    LoginPaths,
    ProjectPaths,
    RunMetadata,
    RunPaths,
    SlurmDependencies,
    SlurmDependency,
    SlurmDependencyType,
    SlurmJob,
    SlurmJobType,
    SlurmParams,
)
from cluster_utils.utils import (
    ON_CLUSTER,
    ArgParseable,
    EnumAction,
    PythonPackage,
    RunnerStage,
)
from cluster_utils.utils.logging import DEFAULT_LOG_LEVEL, get_logging_manager
from cluster_utils.utils.venv import VenvCreator, VenvPaths
from cluster_utils.workflow import FullWorkflow
from cluster_utils.workflow_utils import ArgParser, find_subclasses_in_script

logger = logging.getLogger(Path(__file__).name)


@dataclass(frozen=True)
class _LoginRunner(ArgParser):
    """Handles running the portion of a run that occurs in the background
    on a login node."""

    paths: LoginPaths
    job_name_to_slurm_params: dict[str, SlurmParams]
    workflow_arg_source_to_instance: dict[type[ArgParseable], ArgParseable]

    full_workflow: ClassVar[type[FullWorkflow]]

    @staticmethod
    def parser_name() -> str:
        return "Login Runner"

    @staticmethod
    def parser_description() -> str:
        return ("Perform logic on login node of "
                "Digital Research Alliance of Canada cluster.")

    @staticmethod
    def static_argument_sources() -> list[type[ArgParseable]]:
        login_workflow = _LoginRunner.full_workflow.login_workflow()

        argument_sources: list[type[ArgParseable]] = [
            LoginPaths,
            *login_workflow.argument_sources(),
        ]
        for job in login_workflow.jobs():
            argument_sources.append(
                SlurmParams.create_subclass_from_job(job)
            )
        return argument_sources

    def run(self) -> bool:
        """Perform login portion of run.

        Returns
        -------
        Whether login tasks were run successfully.
        """

        workflow = self.full_workflow.login_workflow()

        logger.info("Initializing attempt...")
        logger.debug("Passing argument sources to workflow...")
        if not workflow.receive_argument_sources(
                self.workflow_arg_source_to_instance,
        ):
            return False
        logger.debug("Performing workflow pre-initialization...")
        if not workflow.pre_initialize(self.paths):
            return False
        logger.debug("Performing built-in initialization...")
        if not self.initialize():
            return False
        logger.debug("Performing workflow post-initialization...")
        if not workflow.post_initialize(self.paths):
            return False

        logger.info("Submitting jobs...")
        logger.debug("Performing workflow pre-compute job submission...")
        if not workflow.pre_job_submission(self.paths):
            return False
        logger.debug("Performing built-in compute job submission...")
        if not self.submit_compute_jobs():
            logger.warning(
                "One or more compute jobs failed, skipping post processing."
            )
            return False
        logger.debug("Performing workflow post-compute job submission...")
        if not workflow.post_job_submission(self.paths):
            return False

        logger.debug("Checking for missing outputs...")
        job_to_missing_outputs = self._get_missing_outputs_for_jobs()
        if any(len(o) > 0 for o in job_to_missing_outputs.values()):
            logger.warning(
                "The following jobs are missing one or more outputs, "
                "skipping post-processing:\n\t - %s",
                "\n\t - ".join([
                    f"{job_name}: {len(missing_outputs)}"
                    for job_name, missing_outputs
                    in job_to_missing_outputs.items()
                    if len(missing_outputs) > 0
                ])
            )
        else:
            logger.info("Performing post-processing...")
            logger.debug("Performing workflow pre-post-processing...")
            if not workflow.pre_post_process(self.paths):
                return False
            logger.debug("Performing built-in post-processing...")
            if not self.post_process():
                return False
            logger.debug("Performing workflow post-post-processing...")
            if not workflow.post_post_process(self.paths):
                return False
            logger.info(
                "Run completed successfully! "
                "Results can be found at '%s'.",
                self.paths.run_paths.results_dir,
            )
            return True

        logger.info("Attempt completed successfully!")
        return True

    def _build_package_wheel(self) -> bool:
        """Build wheel for this package, removing any existing wheels.

        Returns
        -------
        bool
            Whether wheel creation was successful.
        """

        # Delete previous instance if one exists
        if self.paths.run_paths.cluster_utils_wheelhouse.is_dir():
            shutil.rmtree(self.paths.run_paths.cluster_utils_wheelhouse)

        self.paths.run_paths.cluster_utils_wheelhouse.mkdir()
        VenvCreator.create_wheelhouse(
            CLUSTER_UTILS_PACKAGE_URL,
            self.paths.run_paths.cluster_utils_wheelhouse
        )
        return len(list(
            self.paths.run_paths.cluster_utils_wheelhouse.glob("*.whl")
        )) > 0

    def _initialize_input_dir(self) -> bool:
        """Initialize input directory.

        Returns
        -------
        bool
            Whether input directory was successfully initialized.
        """

        logger.debug("Initializing input directory...")
        self.paths.run_paths.input_dir.mkdir(parents=True)

        logger.debug("Transferring inputs to input directory...")
        input_path = self.paths.run_paths.input_path
        if input_path is None:
            raise ValueError(
                "Input directory not initialized, input path required."
            )

        self.full_workflow.login_workflow().transfer_input_to_run(
            input_path,
            self.paths.run_paths,
        )

        logger.debug("Initializing run params directory...")
        self.paths.run_paths.params_dir.mkdir(parents=True)
        self.paths.project_paths.to_json(
            self.paths.run_paths.project_paths_json)
        self.paths.run_paths.to_json(self.paths.run_paths.run_paths_json)
        for name, params in self.job_name_to_slurm_params.items():
            params.to_json(
                self.paths.run_paths.build_slurm_params_json_path(name))

        logger.debug("Input directory initialized!")
        return True

    def _redirect_logging_to_attempt_log_file(self) -> None:
        """Redirect all buffered and future log messages to log file for
        the current attempt.
        """

        log_file = self.paths.attempt_paths.login_background_log_file
        if log_file.is_file():
            raise FileExistsError(
                f"Log file for attempt already exists at '{log_file}'."
            )

        get_logging_manager().redirect_all_logging_to_handler(
            FileHandler(log_file, mode="w", encoding="utf-8")
        )

    def initialize(self) -> bool:
        """Perform general initialization for a run.

        Returns
        -------
        Whether initialization was successful.
        """

        self.paths.initialize_run()
        self._redirect_logging_to_attempt_log_file()
        if not self.paths.run_paths.input_dir.is_dir():
            if not self._initialize_input_dir():
                return False

        if not self._build_package_wheel():
            return False
        return True

    def submit_compute_jobs(self) -> bool:
        """Submit user-designed compute jobs.

        Returns
        -------
        bool
            Whether compute jobs completed successfully.
        """

        if len(self.full_workflow.login_workflow().jobs()) <= 0:
            logger.info("No jobs to submit!")
            return True

        metadata = AttemptMetadata.from_json(
            self.paths.attempt_paths.metadata_json
        )
        logger.info(
            "Performing attempt %s of run located at '%s' at '%s' using:"
            "\n\t- cluster-utils %s"
            "\n\t- %s %s"
            "%s",
            self.paths.attempt_paths.attempt_index,
            self.paths.run_paths.run_dir,
            metadata.start_time,
            metadata.cluster_utils_version,
            self.paths.project_paths.project_name,
            metadata.project_version,
            "\n\t- " + "\n\t- ".join([
                f"{name} {version}"
                for name, version in metadata.additional_versions.items()
            ]) if len(metadata.additional_versions) > 0 else "",
        )

        job_to_slurm_id: dict[type[SlurmJob], int | None] = {}
        job_to_success: dict[type[SlurmJob], bool] = {}
        for job in self.full_workflow.login_workflow().jobs():
            depends: list[SlurmDependency] = []
            for depend_job, depend_type in job.job_dependencies().items():
                if depend_job not in job_to_slurm_id:
                    raise RuntimeError(
                        f"Trying to submit job '{job.job_name()}' "
                        f"before dependency '{depend_job.job_name()}'."
                    )
                # Skip adding dependency to jobs that did not run
                slurm_id = job_to_slurm_id[depend_job]
                if slurm_id is None:
                    continue

                depends.append(SlurmDependency(
                    depend_type,
                    (slurm_id,),
                ))
            dependencies = SlurmDependencies(
                dependencies=tuple(depends),
                require_all_dependencies=job.require_all_dependencies(),
            ) if len(depends) > 0 else None

            # TODO: Remove job types in future
            if job.job_type() not in [SlurmJobType.ARRAY, SlurmJobType.SINGLE]:
                raise NotImplementedError(
                    f"Unsupported slurm job type: '{job.job_type}'."
                )

            slurm_id, success = self.submit_slurm_job(
                job,
                dependencies=dependencies,
                is_array=(job.job_type() == SlurmJobType.ARRAY),
            )
            job_to_slurm_id[job] = slurm_id
            job_to_success[job] = success

        self._submit_wait_job([
            slurm_id for slurm_id in job_to_slurm_id.values()
            if slurm_id is not None
        ])
        return all(job_to_success.values())

    def submit_slurm_job(
            self,
            job: type[SlurmJob],
            dependencies: SlurmDependencies | None = None,
            is_array: bool = False,
    ) -> tuple[int | None, bool]:
        """Submit a Slurm job to handle the compute portion of the job.

        Parameters
        ----------
        job
            Job to submit.
        dependencies
            Jobs that this job depends on.
        is_array
            Whether job should be submitted as a Slurm array job or single job.

        Returns
        -------
        tuple[int | None, bool]
            Tuple in the form: (job_id, success).
        """

        job_log_str = "array jobs" if is_array else "job"
        logger.debug(
            "Preparing job submission for '%s' %s.",
            job.job_name(),
            job_log_str,
        )
        compute_job_args = job.compute_job_args()
        cli_project_paths = CliProjectPaths(
            self.paths.project_paths.project_dir
        )
        config = ClusterUtilsConfig.from_toml(cli_project_paths.pyproject_toml)

        requirements_file = config.compute_environment.requirements_file
        venv = VenvCreator(
            VenvPaths(Path()),
            requirements=tuple(
                PythonPackage.from_requirements_txt(requirements_file)
            ) if (requirements_file and requirements_file.is_file())
            else (),
        )

        wrap_args = self._build_slurm_job_python_wrap_args(
            commands=[
                "cluster-compute",
                "--project-dir",
                    self.paths.project_paths.project_dir.resolve(),
                "--attempt-index",
                    str(self.paths.attempt_paths.attempt_index),
                "--run-paths-json",
                    self.paths.run_paths.run_paths_json.resolve(),
                *(compute_job_args if compute_job_args is not None else [])
            ],
            modules=config.compute_environment.modules,
            python_requirements=venv.requirements,
        )

        slurm_params = self.job_name_to_slurm_params[job.job_name()]
        args = slurm_params.build_sbatch_command(
            self.paths,
            wrap_args,
            dependencies,
            is_array,
        )
        if args is None:
            logger.info(
                "No jobs to run for '%s', skipping %s submission!",
                job.job_name(),
                job_log_str,
            )
            return None, True

        if not ON_CLUSTER:
            logger.warning(
                "Cannot run %s on non-cluster, skipping...",
                job_log_str,
            )
            return None, True

        logger.info(
            "Waiting for '%s' %s to complete...",
            job.job_name(),
            job_log_str,
        )
        process = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

        job_id = int(process.stdout.strip().split(";")[0]) \
            if process.stdout else None
        success = process.returncode == 0
        if success:
            logger.info(
                "'%s' %s completed!", job.job_name(), job_log_str)
        else:
            logger.warning(
                "One or more '%s' %s failed. Error code: %s",
                job.job_name(),
                job_log_str,
                process.returncode,
            )
            logger.debug("Job args: %s", args)
            logger.debug("stdout:\n%s",process.stdout)
            logger.debug("stderr:\n%s", process.stderr)

        return job_id, success

    def _build_slurm_job_python_wrap_args(
            self,
            commands: list[str | Path],
            modules: Iterable[str],
            python_requirements: Iterable[PythonPackage],
    ) -> list[str]:
        """Build Slurm job wrap arguments for a job that will load required
        modules and initialize python virtual environment.

        Returns
        -------
        list[str]
            Wrap arguments for a Slurm job.
        """

        if not commands:
            raise ValueError(
                "No commands specified. Building Slurm job args without "
                "providing commands to execute would not actually do anything."
            )

        compute_dir = SLURM_TMP_DIR_ENV_VAR
        venv_name = CliComputePaths.VENV_NAME
        wheelhouse = self.paths.run_paths.cluster_utils_wheelhouse.resolve()

        # Start run in root directory of compute node
        args: list[str] = ["cd", f"${compute_dir}"]

        # Install modules if any were provided
        if any(modules):
            args.extend(["&&", "module", "load", *modules])

        # Create and source virtual environment
        args.extend([
            "&&", "virtualenv", "--app-data", f"${compute_dir}/.cache",
                "--no-download", f"${compute_dir}/{venv_name}",
            "&&", "source", f"${compute_dir}/{venv_name}/bin/activate",
        ])

        # Update pip and install cluster utils wheelhouse
        args.extend([
            "&&", "pip", "install", "--no-index", "--upgrade", "pip",
            "&&", "pip", "install", "--no-index",
            f"--find-links={wheelhouse}", CLUSTER_UTILS_PACKAGE_URL,
        ])

        # Install python requirements if any were provided
        if any(python_requirements):
            args.extend([
                "&&", "pip", "install", "--no-index",
                *[r.requirement_str for r in python_requirements]
            ])

        # Execute user's commands after environment is initialized
        args.extend(["&&", *[str(c) for c in commands]])
        return args

    def _submit_wait_job(self, dependency_ids: list[int]) -> None:
        """Submit dummy job to make sure all previous jobs are complete before
        performing post-processing.
        """

        # Skip dummy job creation if no other jobs were submitted this run
        if len(dependency_ids) == 0:
            return

        dependencies = SlurmDependencies(
            (
                SlurmDependency(
                    SlurmDependencyType.AFTER_ANY,
                    tuple(dependency_ids)
                ),
            ),
            require_all_dependencies=True,
        )
        logger.info("Waiting for jobs to complete...")
        with tempfile.NamedTemporaryFile(
                mode="w+t",
                suffix=".log",
                delete_on_close=False,
        ) as tmp:
            # Flush and release file lock so subprocess can access
            tmp.close()
            subprocess.run(
                [
                    "sbatch",
                    f"--job-name={self.paths.project_paths.project_name}-wait",
                    f"--account={self.paths.project_paths.account}",
                    "--cpus-per-task=1",
                    "--mem=256M",
                    "--time=00:01:00",
                    f"--output={tmp.name}",
                    f"--error={tmp.name}",
                    f"--dependency={dependencies.as_flag_value()}",
                    "--wait",
                    '--wrap="true"',
                ],
                check=False,
            )
        logger.info("All jobs complete!")

    def _get_missing_outputs_for_jobs(self) -> dict[str, list[Path]]:
        """Get missing outputs for each job.

        Returns
        -------
        dict[str, list[Path]]
            Dictionary mapping job names to their missing outputs.
        """

        return {
            job.job_name(): job.get_missing_output_input_files(
                self.paths.run_paths
            )
            for job in self.full_workflow.login_workflow().jobs()
        }

    def post_process(self) -> bool:
        """Performing post-processing after the compute stage completes.

        Returns
        -------
        Whether post-processing was successful.
        """

        logger.debug("Logging attempt metadata...")
        if not self._log_metadata():
            return False

        logger.debug("Writing run metadata JSON...")
        if not self._write_run_metadata_json():
            return False

        logger.info("Zipping results...")
        if not self._zip_results():
            return False
        return True

    def _log_metadata(self) -> bool:
        """Write log message summarizing metadata about attempts of run."""

        run_metadata = self.paths.run_metadata
        logger.info(
            "This run was performed between %s and %s using:"
            "\n\t- cluster-utils %s"
            "\n\t- %s %s"
            "%s",
            run_metadata.start_time,
            run_metadata.end_time,
            run_metadata.cluster_utils_version_end \
                if run_metadata.is_cluster_utils_version_constant \
                else f"{run_metadata.cluster_utils_version_start} - "
                     f"{run_metadata.cluster_utils_version_end}",
            self.paths.project_paths.project_name,
            run_metadata.project_version_end \
                if run_metadata.is_project_version_constant \
                else f"{run_metadata.project_version_start} - "
                     f"{run_metadata.project_version_end}",
            "\n\t- " + "\n\t- ".join([
                f"{name} {run_metadata.additional_versions_end[name]}" \
                    if run_metadata.is_additional_versions_constant \
                    else f"{run_metadata.additional_versions_start[name]} - "
                         f"{run_metadata.additional_versions_end[name]}"
                for name in run_metadata.additional_versions_names
            ]) if len(run_metadata.additional_versions_names) > 0 else "",
        )
        return True

    def _zip_results(self) -> bool:
        """Zip all results for the run into the run's results directory.

        Returns
        -------
        bool
            Whether results were successfully zipped.
        """

        name_to_paths = self.full_workflow.login_workflow().get_results_to_zip(
            self.paths.run_paths,
        )
        for name, paths in name_to_paths.items():
            if not self._create_zip(name, paths):
                return False

        return True

    def _create_zip(self, name: str, input_to_output: dict[Path, Path]) -> bool:
        """Create a zip file.

        Parameters
        ----------
        name
            Name of zip file (with ``.zip`` suffix omitted).
        input_to_output
            Mapping between absolute paths of input files to their paths
            relative to the root of the zip file.

        Returns
        -------
        bool
            Whether zip creation was successful.
        """

        zip_path = (self.paths.run_paths.results_dir / name).with_suffix(".zip")

        # Check if zip file already exists
        if zip_path.is_file():
            logger.debug("'%s' results zip already exists!", name)
            return True

        logger.debug("Creating '%s' results zip...", name)
        with tempfile.TemporaryDirectory() as root_dir:
            root_dir = Path(root_dir)
            base_dir = root_dir / name
            base_dir.mkdir()

            # Copy input files into temp directory
            for input_abs, output_rel in input_to_output.items():
                output_abs = (base_dir / output_rel).resolve()
                output_abs.parent.mkdir(parents=True, exist_ok=True)
                input_abs.copy(output_abs, preserve_metadata=True)

            # Zip temp directory
            shutil.make_archive(
                str(zip_path.with_suffix("")),
                "zip",
                root_dir=root_dir,
            )

        # Confirm zip file was created
        if not zip_path.is_file():
            logger.warning(
                f"Failed to create '{name}' zip file at '{zip_path}'."
            )
            return False
        return True

    def _write_run_metadata_json(self) -> bool:
        """Write run metadata JSON in results directory.

        Returns
        -------
        bool
            Whether run metadata JSON was written successfully.
        """

        attempt_metadatas = self.paths.attempt_metadatas
        metadata = RunMetadata.from_attempt_metadatas(attempt_metadatas)
        meta_json = self.paths.run_paths.run_metadata_results_json
        meta_json.parent.mkdir(exist_ok=True, parents=True)

        # Write run metadata JSON
        meta_json.write_text(
            json.dumps(metadata.to_human_readable_dict(), indent=2),
            encoding="utf-8",
        )

        # Confirm JSON exists
        if not meta_json.is_file():
            logger.warning(
                f"Failed to create run metadata results JSON at '{meta_json}'."
            )
            return False
        return True

    @classmethod
    def from_custom_args(cls, args: argparse.Namespace, **kwargs) -> Self:
        if len(kwargs) > 0:
            raise ValueError(f"Unexpected keyword arguments: {kwargs}.")

        paths = LoginPaths.from_custom_args(
            args,
            project_name=cls.full_workflow.project_name(),
        )

        job_name_to_inst = {}
        for job in cls.full_workflow.login_workflow().jobs():
            slurm_params_type = SlurmParams.create_subclass_from_job(job)
            if job.job_name() in job_name_to_inst:
                raise KeyError("Multiple SlurmJobs with same job_name.")

            # Use cached slurm params as fallbacks if present
            json_path = paths.run_paths.build_slurm_params_json_path(job.job_name())
            fallbacks: dict[str, Any] = asdict(
                SlurmParams.from_json(json_path)
            ) if json_path.is_file() else {}

            job_name_to_inst[job.job_name()] = slurm_params_type.from_args(
                args,
                **fallbacks
            )

        return cls(
            paths=paths,
            job_name_to_slurm_params=job_name_to_inst,
            workflow_arg_source_to_instance={
                s: s.from_args(args) for s
                in cls.full_workflow.login_workflow().argument_sources()
            },
        )


@dataclass(frozen=True)
class _ComputeRunner(ArgParser):
    """Abstract class that handles running the portion of a run that occurs
    on a cluster's compute node."""

    paths: ComputePaths
    job_data: ArrayJobData | None = None

    full_workflow: ClassVar[type[FullWorkflow]]

    @staticmethod
    def parser_name() -> str:
        return "Compute Runner"

    @staticmethod
    def parser_description() -> str:
        return ("Perform logic on compute node of "
                "Digital Research Alliance of Canada cluster.")

    @staticmethod
    def static_argument_sources() -> list[type[ArgParseable]]:
        return [ArrayJobInstanceParams]

    @classmethod
    def _get_current_job(cls) -> type[SlurmJob]:
        slurm_job_name = os.getenv(SLURM_JOB_NAME_ENV_VAR)
        if slurm_job_name is None:
            raise RuntimeError(
                f"Could not find '{SLURM_JOB_NAME_ENV_VAR}' in environment. "
                "Are you sure this is being run on a compute node?"
            )

        slurm_job_name_to_job = {
            j.slurm_job_name(): j
            for j in cls.full_workflow.login_workflow().jobs()
        }
        if slurm_job_name not in slurm_job_name_to_job:
            raise KeyError(
                f"Could not find SlurmJob with slurm job name "
                f"'{slurm_job_name}'. "
                f"Jobs: {list(slurm_job_name_to_job.keys())}"
            )

        return slurm_job_name_to_job[slurm_job_name]

    def run(self) -> bool:
        """Perform a compute run."""

        compute_workflow = self.full_workflow.compute_workflow()
        job = self._get_current_job()

        logger.debug("Performing workflow pre-initialization...")
        if not compute_workflow.pre_initialize(self.paths):
            return False
        logger.debug("Performing job pre-initialization...")
        if not job.pre_initialize(self.paths):
            return False
        logger.debug("Performing built-in initialization...")
        if not self._initialize_file_structure():
            return False
        logger.debug("Performing workflow post-initialization...")
        if not compute_workflow.post_initialize(self.paths):
            return False
        logger.debug("Performing job post-initialization...")
        if not job.post_initialize(self.paths):
            return False

        logger.debug("Performing workflow pre-computation...")
        if not compute_workflow.pre_computation(self.paths):
            return False
        logger.debug("Performing job computations...")
        if not job.perform_computations(self.paths):
            return False
        logger.debug("Performing workflow post-computation...")
        if not compute_workflow.post_computation(self.paths):
            return False

        logger.debug("Performing workflow pre-post-process...")
        if not compute_workflow.pre_post_process(self.paths):
            return False
        logger.debug("Performing job pre-post-process...")
        if not job.pre_post_process(self.paths):
            return False
        logger.debug("Performing workflow post-post-process...")
        if not compute_workflow.post_post_process(self.paths):
            return False
        logger.debug("Performing job post-post-process...")
        if not job.post_post_process(self.paths):
            return False

        logger.info("Compute stage completed successfully!")
        return True

    def _initialize_file_structure(self) -> bool:
        """Initialize compute file structure.

        Returns
        -------
        Whether initialization was successful.
        """

        logger.debug("Initializing compute node file structure...")
        if not self.paths.compute_node_paths.compute_dir.is_dir():
            raise NotADirectoryError(
                f"Could not find compute dir at "
                f"'{self.paths.compute_node_paths.compute_dir}'."
            )

        # Initialize input dir
        self.paths.compute_node_paths.input_dir.mkdir()
        if self.job_data:
            for path in self.job_data.input_paths:
                shutil.copy2(path, self.paths.compute_node_paths.input_dir)

            # Validate that all inputs are now found on compute node
            if (len(self.paths.compute_node_paths.inputs)
                    != len(self.job_data.input_paths)
            ):
                raise RuntimeError(
                    f"Expected {len(self.job_data.input_paths)} "
                    f"inputs in compute input dir, "
                    f"found {len(self.paths.compute_node_paths.inputs)}. "
                    f"Expected inputs: "
                    f"{[p.name for p in self.job_data.input_paths]}, "
                    f"inputs found: "
                    f"{[p.name for p in self.paths.compute_node_paths.inputs]}."
                )

        # Initialize output dir
        self.paths.compute_node_paths.output_dir.mkdir()
        return True

    @classmethod
    def from_custom_args(cls, args: argparse.Namespace, **kwargs) -> Self:
        if len(kwargs) > 0:
            raise ValueError(f"Unexpected kwargs: {kwargs}.")

        array_job_params = ArrayJobInstanceParams.from_args(args)
        run_paths: RunPaths = RunPaths.from_json(array_job_params.run_paths_json)
        login_paths = LoginPaths(
            project_paths=ProjectPaths.from_json(run_paths.project_paths_json),
            run_paths=run_paths,
            attempt_paths=AttemptPaths.from_attempt_index(
                run_paths.attempts_dir,
                array_job_params.attempt_index,
            )
        )

        job_data = ArrayJobData.from_json(
            ArrayJobData.build_json_path(
                login_paths.attempt_paths.get_array_job_data_dir_for_job(
                    cls._get_current_job()
                ),
                array_job_params.array_job_index,
            )
        ) if array_job_params.array_job_index is not None else None

        return cls(
            paths=ComputePaths(
                login_paths=login_paths,
                compute_node_paths=ComputeNodePaths(
                    array_job_params.compute_dir
                ),
            ),
            job_data=job_data,
        )


@dataclass(frozen=True)
class _ClusterRunners:
    """Manager class for orchestrating which stage to run."""

    _workflow_class: type[FullWorkflow]
    _stage: RunnerStage

    def run_stage(self, arguments: Iterable[str] | None = None) -> bool:
        """Perform stage of program.

        Parameters
        ----------
        arguments
            (Optional) When provided, uses given args instead of argv.

        Returns
        -------
        Whether stage was run successfully.
        """

        # TODO: Find better solution for static class variable hacks
        match self._stage:
            case RunnerStage.LOGIN:
                logger.info("Running login stage...")
                _LoginRunner.full_workflow = self._workflow_class
                return _LoginRunner.from_args(arguments).run()
            case RunnerStage.COMPUTE:
                get_logging_manager().redirect_all_logging_to_handler(
                    StreamHandler(stream=sys.stdout)
                )
                logger.info("Running compute stage...")
                _ComputeRunner.full_workflow = self._workflow_class
                return _ComputeRunner.from_args(arguments).run()
            case _:
                raise ValueError(f"Unsupported runner stage: {self._stage}.")

    @classmethod
    def from_args(
            cls,
            arguments: Iterable[str] | None = None,
            **kwargs
    ) -> Self:
        """Create an instance populated with command line arguments."""

        parser = argparse.ArgumentParser(
            prog="Cluster Runners",
            description="Handles running the different stages of a program on "
                        "a cluster.",
            add_help=False,
        )
        parser.add_argument(
            "--runner-stage",
            help="Stage to perform for runner. Only for internal use.",
            type=RunnerStage,
            default=RunnerStage.LOGIN,
            action=EnumAction,
        )
        args, _ = parser.parse_known_args(arguments)

        return cls(_stage=args.runner_stage, **kwargs)


def _build_argument_parser() -> argparse.ArgumentParser:
    """Create argument parser for cluster runner.

    Returns
    -------
    argparse.ArgumentParser
        Created argument parser.
    """

    parser = argparse.ArgumentParser(
        description="Cluster Runner",
        add_help=False,
    )
    parser.add_argument(
        "--log-level",
        type=int,
        default=DEFAULT_LOG_LEVEL,
        help="Argparse logging level to use."
    )
    parser.add_argument(
        "--project-dir",
        type=Path,
        help="Path to root directory of project.",
        required=True,
    )
    return parser


def _find_user_workflow_class(workflow_script: Path) -> type[FullWorkflow]:
    """Find user-defined FullWorkflow class definition in workflow script.

    Parameters
    ----------
    workflow_script
        Workflow script to find FullWorkflow class definition within.

    Returns
    -------
    type[FullWorkflow]
        User-defined FullWorkflow class definition from workflow script.
    """

    target_type: type = FullWorkflow
    if not workflow_script.is_file():
        raise FileNotFoundError(
            f"Could not find workflow script at '{workflow_script}'."
            f"Update config TOML `{WORKFLOW_SCRIPT_TOML_FIELD_NAME}` "
            f"to point to your workflow script."
        )
    subclasses: list[type[FullWorkflow]] = find_subclasses_in_script(
        workflow_script,
        target_type,
    )
    if len(subclasses) != 1:
        raise RuntimeError(
            f"Could not find subclass of `{target_type}` in workflow script at "
            f"'{workflow_script}'. Define a class in workflow script that "
            f"inherits from `{target_type}`.")

    return subclasses[0]


def _find_user_workflow_class_from_args(
        arguments: Iterable[str] | None = None,
) -> type[FullWorkflow]:
    """Get the user-defined FullWorkflow class definition using config TOML.

    Parameters
    ----------
    arguments
        Arguments to parse.

    Returns
    -------
    type[FullWorkflow]
        User-defined FullWorkflow class definition.
    """

    args, _ = _build_argument_parser().parse_known_args(arguments)
    paths = CliProjectPaths(args.project_dir.resolve())
    if not paths.pyproject_toml.is_file():
        raise FileNotFoundError(
            f"Could not find config TOML at '{paths.pyproject_toml}'. "
            "Have you run `cluster-init` on this project?"
        )
    config = ClusterUtilsConfig.from_toml(paths.pyproject_toml)

    return _find_user_workflow_class(
        config.general_config.get_workflow_script_path(paths.project_dir)
    )


def get_argument_sources_for_stage(
        stage: RunnerStage = RunnerStage.LOGIN,
        arguments: Iterable[str] | None = None,
) -> list[type[ArgParseable]]:
    """Get classes of command line argument sources for the given stage.

    Parameters
    ----------
    stage
        Stage to get argument sources for.
    arguments
        Arguments to parse when finding workflow class.

    Returns
    -------
    list[type[ArgParseable]]
        Argument sources for the given stage.
    """

    workflow_class = _find_user_workflow_class_from_args(arguments)
    match stage:
        case RunnerStage.LOGIN:
            _LoginRunner.full_workflow = workflow_class
            return _LoginRunner.static_argument_sources()
        case RunnerStage.COMPUTE:
            _ComputeRunner.full_workflow = workflow_class
            return _ComputeRunner.static_argument_sources()
        case _:
            raise ValueError(f"Unsupported runner stage: {stage}.")


# TODO: Maybe remove main function and split into separate modules
#  since we can call any class/function we want from cli?
def main(arguments: Iterable[str] | None = None) -> None:
    """Perform a stage of a run on a cluster.

    Parameters
    ----------
    arguments
        (Optional) When provided, uses given args instead of command line args.
    """

    args, _ = _build_argument_parser().parse_known_args(arguments)
    get_logging_manager().set_root_log_level(args.log_level)

    if not _ClusterRunners.from_args(
        arguments=arguments,
        _workflow_class=_find_user_workflow_class_from_args(arguments),
    ).run_stage(arguments):
        logger.warning(
            "Something went wrong during running of stage. "
            "See logs for details."
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
