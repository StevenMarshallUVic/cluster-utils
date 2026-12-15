"""Configurations for a project.

NOTE: Must be backward compatible with python 3.9.25 for use on clusters.
"""

from __future__ import annotations

try:
    import tomllib
except ModuleNotFoundError:
    # noinspection protected-member
    import pip._vendor.tomli as tomllib

from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

# Cannot import Self due to cluster defaulting to python 3.9
from typing import Any, TypeVar

CLUSTER_UTILS_TOOL_TABLE_NAME = "cluster-utils"
LOGIN_TABLE_NAME = "login"
COMPUTE_TABLE_NAME = "compute"
WORKFLOW_SCRIPT_TOML_FIELD_NAME = "workflow-script"
DEFAULT_ACCOUNT_TOML_FIELD_NAME = "default-account"
ADDITIONAL_VERSIONS_TOML_FIELD_NAME = "additional-versions"
MODULES_TOML_FIELD_NAME = "modules"
PYTHON_REQUIREMENTS_TOML_FIELD_NAME = "python-requirements"


_GeneralConfigType = TypeVar("_GeneralConfigType", bound="GeneralConfig")
@dataclass(frozen=True)
class GeneralConfig:
    workflow_script_rel_path: Path
    default_account: str | None = None
    additional_versions: MappingProxyType[str, str] = field(
        default_factory=lambda: MappingProxyType({})
    )

    def get_workflow_script_path(self, project_dir: Path) -> Path:
        return (project_dir / self.workflow_script_rel_path).resolve()

    def get_workflow_script_module_path(self) -> str:
        return ".".join(self.workflow_script_rel_path.with_suffix("").parts)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> _GeneralConfigType:
        account = d.pop(DEFAULT_ACCOUNT_TOML_FIELD_NAME, None)
        if account is not None and account.strip() == "":
            account = None

        instance = cls(
            workflow_script_rel_path=Path(
                d.pop(WORKFLOW_SCRIPT_TOML_FIELD_NAME)
            ),
            default_account=account,
            additional_versions=MappingProxyType(
                d.pop(ADDITIONAL_VERSIONS_TOML_FIELD_NAME, {})
            ),
        )

        if len(d) != 0:
            raise ValueError(f"Remaining values: {d}.")

        return instance


_EnvironmentConfigType = TypeVar(
    "_EnvironmentConfigType",
    bound="EnvironmentConfig"
)
@dataclass(frozen=True)
class EnvironmentConfig:
    modules: tuple[str, ...]
    requirements_file: Path | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> _EnvironmentConfigType:
        requirements_file: str = d.pop(
            PYTHON_REQUIREMENTS_TOML_FIELD_NAME,
            "",
        )
        if not isinstance(requirements_file, str):
            raise TypeError(
                f"'{PYTHON_REQUIREMENTS_TOML_FIELD_NAME}' expected type str, "
                f"got {type(requirements_file)}"
            )

        instance = cls(
            modules=tuple(d.pop(MODULES_TOML_FIELD_NAME)),
            requirements_file=Path(requirements_file) \
                if requirements_file != "" else None,
        )
        if len(d) != 0:
            raise ValueError(f"Remaining values: {d}.")

        return instance


_ClusterConfigType = TypeVar("_ClusterConfigType", bound="ClusterUtilsConfig")
@dataclass(frozen=True)
class ClusterUtilsConfig:
    general_config: GeneralConfig
    login_environment: EnvironmentConfig
    compute_environment: EnvironmentConfig

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> _ClusterConfigType:
        cluster_utils_dict = d.get("tool").get(CLUSTER_UTILS_TOOL_TABLE_NAME)
        login_table = cluster_utils_dict.pop(LOGIN_TABLE_NAME)
        compute_table = cluster_utils_dict.pop(COMPUTE_TABLE_NAME)
        instance = cls(
            general_config=GeneralConfig.from_dict(cluster_utils_dict),
            login_environment=EnvironmentConfig.from_dict(login_table),
            compute_environment=EnvironmentConfig.from_dict(compute_table),
        )
        if len(cluster_utils_dict) != 0:
            raise ValueError(f"Remaining values: {cluster_utils_dict}.")

        return instance

    @classmethod
    def from_toml(cls, toml: Path) -> _ClusterConfigType:
        if not toml.is_file():
            raise FileNotFoundError(
                f"Cluster config TOML not found at '{toml}'"
            )

        return cls.from_dict(tomllib.loads(toml.read_text(encoding="utf-8")))
