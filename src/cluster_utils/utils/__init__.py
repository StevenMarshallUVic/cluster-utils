"""Utilities used when running jobs on a cluster."""

from __future__ import annotations

import argparse
import copyreg
import datetime
import json
import logging
import os
import shutil
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Sequence
from dataclasses import MISSING, asdict, dataclass, fields
from enum import Enum, StrEnum, auto
from os import PathLike
from pathlib import Path
from subprocess import CompletedProcess, Popen, SubprocessError
from types import MappingProxyType
from typing import Any, Self
from warnings import deprecated

from packaging.version import Version

LMOD_ENV_VAR = "LMOD_CMD"
ON_CLUSTER = LMOD_ENV_VAR in os.environ


def pickle_mapping_proxy(mp) -> tuple[type, Any]:
    """Helper method for pickling MappingProxyType.

    Parameters
    ----------
    mp
        MappingProxyType to convert.

    Returns
    -------
    tuple[type, Any]
        Tuple in format for use with ``copyreg.pickle``.
    """

    return MappingProxyType, (dict(mp),)
    # return MappingProxyType, (ClusterJsonEncoder().encode(mp),)


copyreg.pickle(MappingProxyType, pickle_mapping_proxy)


class RunnerStage(StrEnum):
    """Stages of cluster program."""

    LOGIN = auto()
    """Stage performed in the background on a cluster's login node."""
    COMPUTE = auto()
    """Stage performed on a cluster's compute node."""


@deprecated("Create subprocess commands for each individual use case.")
def run_subprocess_command(
        args: str | Path | list[str | Path],
        logger: logging.Logger | None = None,
        output_logging_level: int = logging.DEBUG,
        shell: bool = False,
) -> bool:
    """Run command using subprocess.

    Parameters
    ----------
    args
        Command to execute in the subprocess.
    logger
        (Optional) Logger to use for writing output.
        If not supplied, uses print to write output.
    output_logging_level
        Maximum logging level up to which command output should be written.
        For example, setting `output_logging_level=logging.INFO` will write the
        output of the command as long as the provided logger's level is INFO
        or lower.
        Does nothing if `logger` is not supplied.
    shell
         When True, the specified command will be executed through the shell.

    Returns
    -------
    bool
        Whether the subprocess command returned a 0 return code.
    """

    log_output = logger.isEnabledFor(output_logging_level) if logger else False
    with subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        bufsize=1,
        shell=shell,
    ) as process:
        if process.stdout is not None and log_output:
            for line in process.stdout:
                print(line, end="")

        return_code = process.wait()
        if return_code != 0:
            log_message = f"Command failed with return code {return_code}."
            if process.stdout is not None and not log_output:
                log_message += " See console output below:"

            if logger:
                logger.error(log_message)
            else:
                print(log_message)

            if process.stdout is not None and not log_output:
                for line in process.stdout:
                    print(line, end="")

            return False
    return True


class _BaseCustomSubprocessError(SubprocessError):
    def __init__(
            self,
            title: str,
            args: str | bytes | PathLike[str] | PathLike[bytes]
                  | Sequence[str | bytes | PathLike[str] | PathLike[bytes]],
            return_code: int,
            stdout: str | None = None,
            stderr: str | None = None,
    ):
        """Error caused by subprocess command failing.

        Parameters
        ----------
        title
            Explanation of command run using subprocess.
        return_code
            Return code of command.
        stdout
            (Optional) Stdout from command.
        stderr
            (Optional) Stderr from command.
        """

        message = (
            f"{title} failed with return code {return_code}.\n"
            f"Args: {args}"
        )
        if stdout:
            message += f"\nStdout:\n{stdout}"
        if stderr:
            message += f"\nStderr:\n{stderr}"
        super().__init__(message)


class SubprocessRunError(_BaseCustomSubprocessError):
    def __init__(self, title: str, process: CompletedProcess):
        """Error caused by a ``subprocess.run`` command failing.

        Parameters
        ----------
        title
            Explanation of command run using subprocess.
        process
            Process that failed.
        """

        self.process = process
        super().__init__(
            title,
            process.args,
            process.returncode,
            process.stdout,
            process.stderr,
        )


class SubprocessPopenError(_BaseCustomSubprocessError):
    def __init__(self, title: str, popen: Popen):
        """Error caused by a ``subprocess.Popen`` command failing.

        Parameters
        ----------
        title
            Explanation of command run using subprocess.
        popen
            Popen that failed.
        """

        self.popen = popen
        super().__init__(
            title,
            popen.args,
            popen.returncode,
            popen.stdout.read(),
            popen.stderr.read(),
        )


@dataclass(frozen=True)
class PythonPackage:
    name: str
    version: str | None = None
    link: str | None = None

    @property
    def requirement_str(self) -> str:
        target = self.link or self.name

        if self.version is None:
            return target

        version = self.version \
            if ON_CLUSTER \
            else self.version.removesuffix('+computecanada')
        return f"{target}=={version}"

    @classmethod
    def from_requirements_txt(cls, file: Path) -> list[Self]:
        """Create instance with requirements parsed from requirements file.

        Parameters
        ----------
        file
            Path to requirements file.

        Raises
        ------
        FileNotFoundError
            If requirements file does not exist.
        """

        if not file.is_file():
            raise FileNotFoundError(
                f"Requirements file not found at '{file}'."
            )

        return [
            cls.from_requirement_str(line.strip())
            for line in file.read_text(encoding="utf-8").splitlines()
        ]

    @classmethod
    def from_requirement_str(cls, requirement: str) -> Self:
        if "==" in requirement:
            parts = requirement.split("==")
            return cls(parts[0].strip(), version=parts[1].strip())

        if " @ " in requirement:
            parts = requirement.split(" @ ")
            return cls(parts[0].strip(), link=parts[1].strip())

        raise NotImplementedError(
            f"Unsupported requirement format: '{requirement}'."
        )

    @classmethod
    def from_pip_list_cmd_output(cls, output: str) -> list[Self]:
        lines = output.splitlines()

        # 0-based character position of space between name and version columns
        col_split_index = lines[1].find(" ")

        return [
            cls(
                name=package_line[:col_split_index].strip(),
                version=package_line[col_split_index:].strip(),
            )
            for package_line in lines[2:] # Skip heading lines
        ]


@dataclass(frozen=True)
class CustomJsonType:
    var_type: type
    name: str
    _encode_callable: Callable[[Any], Any]
    _decode_callable: Callable[[Any], Any]

    TYPE_KEY = "__type__"
    VALUE_KEY = "value"

    def encode_item(self, item) -> dict[str, Any]:
        return {
            self.TYPE_KEY: self.name,
            self.VALUE_KEY: self._encode_callable(item),
        }

    def decode_item(self, item: dict[str, Any]) -> Any:
        return self._decode_callable(item[self.VALUE_KEY])

class ClusterJsonEncoder(json.JSONEncoder):
    """JSON encoder for serializing and deserializing non-standard variables."""

    CUSTOM_JSON_TYPES: tuple[CustomJsonType, ...] = (
        CustomJsonType(
            var_type=Path,
            name="pathlib.Path",
            _encode_callable=lambda p: str(p),
            _decode_callable=Path,
        ),
        # Must come before datetime.date since datetime is subclass of date
        CustomJsonType(
            var_type=datetime.datetime,
            name="datetime.datetime",
            _encode_callable=lambda dt: dt.isoformat(),
            _decode_callable=datetime.datetime.fromisoformat,
        ),
        CustomJsonType(
            var_type=datetime.date,
            name="datetime.date",
            _encode_callable=lambda d: d.isoformat(),
            _decode_callable=datetime.date.fromisoformat,
        ),
        CustomJsonType(
            var_type=Version,
            name="packaging.Version",
            _encode_callable=lambda v: str(v),
            _decode_callable=Version,
        ),
        CustomJsonType(
            var_type=RunnerStage,
            name="cluster_utils.RunnerStage",
            _encode_callable=lambda r: str(r),
            _decode_callable=RunnerStage,
        ),
        CustomJsonType(
            var_type=MappingProxyType,
            name="MappingProxyType",
            _encode_callable=lambda t: ClusterJsonEncoder._encode(
                dict(t)
            ),
            _decode_callable=MappingProxyType,
        ),
        CustomJsonType(
            var_type=tuple,
            name="tuple",
            _encode_callable=lambda t: ClusterJsonEncoder._encode(
                list(t)
            ),
            _decode_callable=tuple,
        ),
    )

    CUSTOM_TYPES_BY_NAME = MappingProxyType(
        {t.name: t for t in CUSTOM_JSON_TYPES}
    )

    @classmethod
    def _encode(cls, item) -> Any:
        """Extra JSON encoding to add support for additional types.

        Parameters
        ----------
        item
            Item to encode.

        Returns
        -------
        Any
            Encoded item.
        """

        for custom_type in cls.CUSTOM_JSON_TYPES:
            if isinstance(item, custom_type.var_type):
                return custom_type.encode_item(item)

        if isinstance(item, dict):
            return {k: cls._encode(v) for k, v in item.items()}
        if isinstance(item, list):
            return [cls._encode(i) for i in item]
        return item

    def iterencode(self, o: Any, _one_shot=False):
        return super().iterencode(self._encode(o), _one_shot=_one_shot)

    def encode(self, o: Any) -> str:
        return super().encode(self._encode(o))

    @classmethod
    def decode(cls, item):
        """Decode JSON using metadata added during custom encoding.

        Parameters
        ----------
        item
            Item to attempt to decode.

        Returns
        -------
        Any
            Decoded item.
        """

        if isinstance(item, dict) and CustomJsonType.TYPE_KEY in item:
            custom_type = cls.CUSTOM_TYPES_BY_NAME.get(
                item[CustomJsonType.TYPE_KEY],
                None
            )
            if custom_type is None:
                raise ValueError(
                    f"Unsupported JSON custom type: "
                    f"'{item[CustomJsonType.TYPE_KEY]}'."
                )

            return custom_type.decode_item(item)

        return item


class EnumAction(argparse.Action):
    """Argparse action for handling Enums.
    https://stackoverflow.com/a/60750535/21695189
    """

    def __init__(self, **kwargs):
        # Pop off the type value
        enum_type = kwargs.pop("type", None)

        # Ensure an Enum subclass is provided
        if enum_type is None:
            raise ValueError(
                "'type' must be assigned an Enum when using EnumAction"
            )
        if not issubclass(enum_type, Enum):
            raise TypeError("'type' must be an Enum when using EnumAction")

        # Generate choices from the Enum
        kwargs.setdefault("choices", tuple(e.name for e in enum_type))

        super().__init__(**kwargs)

        self._enum = enum_type

    def __call__(
            self,
            parser,
            namespace,
            values,
            option_string=None
    ):
        if not isinstance(values, str):
            return

        # Convert value back into an Enum
        value = self._enum[values]
        setattr(namespace, self.dest, value)


@dataclass(frozen=True)
class JsonSerializable(ABC):
    """Interface for adding JSON serialization support to a dataclass."""

    @classmethod
    def json_encoder(cls) -> type[json.JSONEncoder]:
        """Virtual method that allows child classes to override default encoder.
        """
        return ClusterJsonEncoder

    def to_json(
            self,
            output_json: Path,
            parents: bool = True,
            overwrite: bool = False,
            **kwargs
    ) -> None:
        """Write JSON file with all fields of dataclass serialized as a
        dictionary.

        Parameters
        ----------
        output_json
            Path to write JSON file to.
        parents
            Whether to create parent directory if it doesn't exist.
        overwrite
            Whether to overwrite an existing JSON at the same path.
            If False, raises an error if a file already exists at the path.
        kwargs
            Keyword arguments to pass to `json.dump`.

        Raises
        ------
        FileExistsError
            If ``overwrite=False`` and a file already exists at ``output_json``.
        FileNotFoundError
            If JSON file was not found after writing.
        """

        if output_json.is_file() and not overwrite:
            raise FileExistsError(
                f"File already exists at '{output_json}'. "
                "Refusing to overwrite "
                "(use `overwrite=True` if you want to overwrite)."
            )

        if parents:
            output_json.parent.mkdir(exist_ok=True, parents=True)

        output_json.write_text(
            json.dumps(
                asdict(self),
                cls=self.json_encoder(),
                **kwargs
            ),
            encoding="utf-8",
        )

        if not output_json.is_file():
            raise FileNotFoundError(
                f"Failed to create JSON at '{output_json}'."
            )

    @classmethod
    def from_json(cls, input_json: Path):
        """Create instance of dataclass with fields populated from JSON file.

        Parameters
        ----------
        input_json
            JSON file to read data from.

        Raises
        ------
        FileNotFoundError
            If ``input_json`` is not a path to a JSON file.
        """

        if not input_json.is_file():
            raise FileNotFoundError(f"Could not find JSON at '{input_json}'.")

        return cls(**json.loads(
            input_json.read_text(encoding="utf-8"),
            object_hook=cls.json_encoder().decode,
        ))


@dataclass(frozen=True)
class ArgParseable(ABC):
    """Interface for adding argument parsing support to a dataclass."""

    @classmethod
    @abstractmethod
    def add_arguments(
            cls,
            parser: argparse.ArgumentParser,
            group: argparse._ArgumentGroup | None = None,
            prefix: str | None = None,
    ) -> None:
        """Abstract method for adding arguments to an argument parser."""
        raise NotImplementedError

    @classmethod
    def from_args(
            cls,
            args: argparse.Namespace,
            **fallbacks: Any,
    ):
        """Create instance of dataclass by populating fields from command line
        arguments, using fallback values if arguments are not provided.

        Parameters
        ----------
        args
            Command line arguments to parse.
        **fallbacks
            Keyword arguments of fallback values to be used for fields not
            supplied in `args`.

        Raises
        ------
        ValueError
            If a value was not found in `args`, a fallback was not supplied,
            and there was not a default value assigned for the field at the
            dataclass-level.
        """

        init_values: dict[str, Any] = {}
        for f in fields(cls):
            if not f.init:
                continue

            name = f.name

            # 1. Value from args if available and not None
            value = getattr(args, name, None)
            if value is not None:
                init_values[name] = value
                continue

            # 2. Fallback value
            if name in fallbacks:
                init_values[name] = fallbacks[name]
                continue

            # 3. Default value from dataclass
            if f.default is not MISSING:
                init_values[name] = f.default
                continue
            if f.default_factory is not MISSING:
                init_values[name] = f.default_factory()
                continue

            # 4. Required field missing`
            raise ValueError(
                f"Failed to create instance of {cls.__name__} "
                f"from parsed arguments. "
                f"Missing required value: '{name}'."
                f"\n\tArgs: {args}."
                f"\n\tMaybe you're missing a `dest=` argument?"
            )

        # noinspection argument-list
        return cls(**init_values)


def staticclass(cls):
    """Decorator to make a class static by preventing instantiation."""

    def __new__(new_cls, *args, **kwargs):
        raise TypeError(
            f"Class {cls.__name__} is static and cannot be instantiated.")

    cls.__new__ = __new__
    return cls


def confirm_program_installed(program: str) -> None:
    """Confirm that a program is on the PATH accessible to python.

    Parameters
    ----------
    program
        Program to check.

    Raises
    ------
    EnvironmentError
        If program is not installed.
    """

    if not shutil.which(program):
        raise OSError(
            f"Command '{program}' not found. Are you sure it's installed?"
        )


def is_help_in_args(arguments: Iterable[str] | None = None) -> bool:
    """Whether help flag(s) are found in arguments.

    Parameters
    ----------
    arguments
        Arguments to parse.
        If not provided, uses default argparse argv parsing.

    Returns
    -------
    bool
        Whether a help flag is found in the arguments.
    """

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "-h", "--help",
        help="show this help message and exit",
        action="store_true",
    )
    args, _ = parser.parse_known_args(arguments)
    return args.help
