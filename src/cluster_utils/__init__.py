import os
from enum import StrEnum, auto
from importlib.metadata import version
from pathlib import Path

from packaging.version import Version


SRC_ROOT_DIR = Path(__file__).parent
CLUSTER_UTILS_PACKAGE_NAME = "cam-cluster-utils"
# TODO: Replace with main branch once testing complete
CLUSTER_UTILS_PACKAGE_URL = "git+https://github.com/StevenMarshallUVic/cluster-utils.git@iss"

VENV_ENV_VAR = "VIRTUAL_ENV"
SLURM_ARRAY_JOB_INDEX_ENV_VAR = "SLURM_ARRAY_TASK_ID"
SLURM_TMP_DIR_ENV_VAR = "SLURM_TMPDIR"
SLURM_JOB_NAME_ENV_VAR = "SLURM_JOB_NAME"
SBATCH_ACCOUNT_ENV_VAR = "SBATCH_ACCOUNT"

IS_DEV_ENVIRONMENT = not "site-packages" in Path(__file__).absolute().parts


class Cluster(StrEnum):
    FIR = auto()
    NARVAL = auto()
    NIBI = auto()
    RORQUAL = auto()
    TRILLIUM = auto()
    KILLARNEY = auto()
    TAMIA = auto()
    VULCAN = auto()


def get_cluster_utils_version() -> Version:
    """Get the currently installed version of the cluster utils package."""
    return Version(version(CLUSTER_UTILS_PACKAGE_NAME))


def get_project_dir() -> Path:
    """Get root directory of project that this package is installed in."""

    venv_dir = os.getenv(VENV_ENV_VAR)
    if not venv_dir:
        raise RuntimeError(
            f"Could not find '{VENV_ENV_VAR}' in environment."
        )

    return Path(venv_dir).parent
