import os
import subprocess
from dataclasses import dataclass
from math import floor
from pathlib import Path
from types import MappingProxyType
from typing import ClassVar, Self

from cluster_utils import Cluster
from cluster_utils.utils import ON_CLUSTER, SubprocessRunError

HOME_ENV_VAR = "HOME"
SCRATCH_ENV_VAR = "SCRATCH"
SBATCH_ACCOUNT_ENV_VAR = "SBATCH_ACCOUNT"
SLURM_ARRAY_JOB_INDEX_ENV_VAR = "SLURM_ARRAY_TASK_ID"
SLURM_CPUS_PER_TASK_ENV_VAR = "SLURM_CPUS_PER_TASK"
SLURM_JOB_ACCOUNT_ENV_VAR = "$SLURM_JOB_ACCOUNT"
SLURM_JOB_ID_ENV_VAR = "SLURM_JOB_ID"
SLURM_JOB_NAME_ENV_VAR = "SLURM_JOB_NAME"
SLURM_MEMORY_ENV_VAR = "SLURM_MEM_PER_NODE"
SLURM_NTASKS_ENV_VAR = "SLURM_NTASKS"
SLURM_TMP_DIR_ENV_VAR = "SLURM_TMPDIR"

SLURM_MAX_JOBS = 1000

CLUSTER_TO_GPUS: MappingProxyType[Cluster, tuple[str, ...]] = MappingProxyType({
    Cluster.FIR: ("h100",),
    Cluster.NARVAL: ("a100",),
    Cluster.NIBI: ("h100",),
    Cluster.RORQUAL: ("h100",),
    Cluster.TRILLIUM: ("h100", "h200", "B200",),
    Cluster.KILLARNEY: ("l40s", "h100",),
    Cluster.TAMIA: ("h100", "h200",),
    Cluster.VULCAN: ("l40s",),
})


@dataclass(frozen=True)
class SlurmJobInfo:
    job_id: str
    user: str
    account: str
    job_name: str
    status: str
    time_left: str
    nodes: int
    cpus: int
    tres_per_n: str
    min_mem: str
    nodelist: str

    @property
    def array_job_index(self) -> int | None:
        return int(self.job_id.split("_")[1]) if "_" in self.job_id else None

    def __post_init__(self):
        object.__setattr__(self, "nodes", int(self.nodes))
        object.__setattr__(self, "cpus", int(self.cpus))


    @classmethod
    def from_squeue_line(cls, line: str) -> Self:
        return cls(*[l for l in line.split(" ") if l.strip()])


@dataclass(frozen=True)
class SlurmMemory:
    value: str

    _UNIT_TO_MULTIPLIER: ClassVar[dict[str, int]] = {
        "G": 1024**3,
        "M": 1024**2,
        "K": 1024,
    }

    @property
    def unit(self) -> str | None:
        """Unit of memory, such as megabytes (``M``) or gigabytes (``G``)."""
        unit = self.value[-1]
        if unit in self._UNIT_TO_MULTIPLIER:
            return unit

        return None

    @property
    def bytes(self) -> int:
        unit = self.unit
        amount = int(self.value.removesuffix(unit) if unit else self.value)
        if unit and unit in self._UNIT_TO_MULTIPLIER:
            amount *= self._UNIT_TO_MULTIPLIER[unit]

        return amount

    def __add__(self, other):
        if not isinstance(other, SlurmMemory):
            return NotImplemented
        return SlurmMemory.from_bytes(self.bytes + other.bytes)

    def __radd__(self, other):
        return self.__add__(other)

    def __sub__(self, other):
        if not isinstance(other, SlurmMemory):
            return NotImplemented
        return SlurmMemory.from_bytes(self.bytes - other.bytes)

    def __rsub__(self, other):
        return self.__sub__(other)

    def __mul__(self, scalar):
        if not isinstance(scalar, (int, float)):
            return NotImplemented
        return SlurmMemory.from_bytes(round(self.bytes * scalar))

    def __rmul__(self, scalar):
        return self.__mul__(scalar)

    def __truediv__(self, scalar):
        if not isinstance(scalar, (int, float)):
            return NotImplemented
        return SlurmMemory.from_bytes(round(self.bytes / scalar))

    def __rtruediv__(self, scalar):
        return self.__truediv__(scalar)

    def __floordiv__(self, scalar):
        if not isinstance(scalar, (int, float)):
            return NotImplemented
        return SlurmMemory.from_bytes(floor(self.bytes / scalar))

    def __rfloordiv__(self, scalar):
        return self.__rfloordiv__(scalar)

    @classmethod
    def from_bytes(cls, b: int) -> Self:
        for unit, mult in cls._UNIT_TO_MULTIPLIER.items():
            if b > mult and b % mult == 0:
                return cls(f"{round(b / mult)}{unit}")

        return cls(str(b))


def get_home_dir() -> str | None:
    """Get home directory of user. Uses environment variable."""
    return os.getenv(HOME_ENV_VAR, None)


def get_scratch_dir() -> str | None:
    """Get scratch directory of user. Uses environment variable."""
    return os.getenv(SCRATCH_ENV_VAR, None)


def get_slurm_default_account() -> str | None:
    """Get default Slurm account for user. Uses environment variable."""
    return os.getenv(SBATCH_ACCOUNT_ENV_VAR, None)


def get_slurm_job_account() -> str | None:
    """Get Slurm account for current job. Uses environment variable."""
    return os.getenv(SLURM_JOB_ACCOUNT_ENV_VAR, None)


def get_slurm_array_job_index() -> int | None:
    """Get current Slurm array job's index. Uses environment variable."""
    array_index = os.getenv(SLURM_ARRAY_JOB_INDEX_ENV_VAR, None)
    return array_index if array_index is None else int(array_index)


def get_slurm_cpus_per_task() -> int | None:
    """Get current Slurm job's CPU allocation. Uses environment variable."""
    cpus = os.getenv(SLURM_CPUS_PER_TASK_ENV_VAR, None)
    return cpus if cpus is None else int(cpus)


def get_slurm_tasks() -> int | None:
    """Get current Slurm job's task allocation. Uses environment variable."""
    tasks = os.getenv(SLURM_NTASKS_ENV_VAR, None)
    return tasks if tasks is None else int(tasks)


def get_slurm_job_id() -> int | None:
    """Get current Slurm job's ID. Uses environment variable."""
    job_id = os.getenv(SLURM_JOB_ID_ENV_VAR, None)
    return job_id if job_id is None else int(job_id)


def get_slurm_job_name() -> str | None:
    """Get current Slurm job's name. Uses environment variable."""
    return os.getenv(SLURM_JOB_NAME_ENV_VAR, None)


def get_slurm_memory() -> str | None:
    """Get current Slurm job's memory allocation. Uses environment variable."""
    return os.getenv(SLURM_MEMORY_ENV_VAR, None)

def get_slurm_time_limit() -> str | None:
  job_id = get_slurm_job_id()
  if not job_id:
    raise RuntimeError("Not running inside a Slurm job (SLURM_JOB_ID not set).")

  process = subprocess.run(
      ["squeue", "-j", str(job_id), "-h", "-o", "%l"],
      capture_output=True,
      text=True,
      check=True,
  )
  return process.stdout.strip()

def get_slurm_compute_node_dir() -> Path | None:
    """Get current Slurm job's assigned compute node local storage.
    Uses environment variable."""
    compute_dir = os.getenv(SLURM_TMP_DIR_ENV_VAR, None)
    return compute_dir if compute_dir is None else Path(compute_dir)


def get_slurm_active_jobs() -> list[SlurmJobInfo]:
    """Get info for all currently pending or running Slurm jobs for the user."""

    if not ON_CLUSTER:
        return []

    process = subprocess.run(
        ["squeue", "-u", "$USER", "-r", "-h"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if process.returncode != 0:
        raise SubprocessRunError("Slurm active job retrieval", process)

    return [
        SlurmJobInfo.from_squeue_line(l)
        for l in process.stdout.splitlines()
    ]


def get_slurm_total_active_jobs() -> int:
    """Number of Slurm jobs currently pending or running for the user."""
    return len(get_slurm_active_jobs())


def get_scontrol_config() -> dict[str, str]:
    """Get config for the current Slurm environment.

    Returns
    -------
    dict[str, str]
        Mapping between config keys and values.
    """

    if not ON_CLUSTER:
        return {}

    process = subprocess.run(
        ["scontrol", "show", "config"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if process.returncode != 0:
        raise SubprocessRunError("scontrol config retrieval", process)

    return {
        line.split("=")[0].strip(): line.split("=")[1].strip()
        for line in process.stdout.splitlines() if "=" in line
    }


def get_current_cluster_name() -> str | None:
    """Get the name of the current cluster.

    Returns
    -------
    str | None
        Name of the current cluster, or None if not on a cluster.
    """

    return get_scontrol_config().get("ClusterName")


def get_current_cluster() -> Cluster | None:
    """Get the current cluster.

    Returns
    -------
    Cluster | None
        The current cluster, or None if not on a cluster.
    """

    cluster_name = get_current_cluster_name()
    return Cluster(cluster_name) if cluster_name else None


def get_gpus_for_cluster(cluster: Cluster | None = None) -> tuple[str, ...]:
    """Get the available GPUs for a cluster.

    Parameters
    ----------
    cluster
        Cluster to get GPUs for.
        When not provided, finds current cluster.

    Returns
    -------
    tuple[str, ...]
        Available GPUs for the cluster.
    """

    if cluster is None:
        cluster = get_current_cluster()

    if cluster is None:
        return ()

    return CLUSTER_TO_GPUS.get(cluster, ())
