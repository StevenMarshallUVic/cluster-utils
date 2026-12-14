import logging
import subprocess
import tempfile
from collections.abc import Iterable
from contextlib import contextmanager
from pathlib import Path

from cluster_utils.utils import confirm_program_installed

logger = logging.getLogger(Path(__file__).name)


APPTAINER_COMMAND = "apptainer"


@contextmanager
def definition_file_from_str(definition: str, **kwargs):
    """Context manager for creating a temporary Apptainer definition file
    from a string.

    Parameters
    ----------
    definition
        Definition string to create temp file for.
    kwargs
        Keyword arguments to pass to ``tempfile.NamedTemporaryFile(**kwargs)``.
    """

    with tempfile.NamedTemporaryFile(**kwargs) as tmp_file:
        path = Path(tmp_file.name)
        path.write_text(definition, encoding="utf-8")
        yield path


def create_image_from_definition(
        definition: Path,
        image: Path,
        fakeroot: bool = False,
) -> bool:
    """Create Apptainer image from an Apptainer definition file.

    Parameters
    ----------
    definition
        Apptainer definition file.
    image
        Where Apptainer image should be created.
    fakeroot
        (Optional) Whether to build the image with the ``--fakeroot`` flag.

        Useful if command is being run on a system without sudo privileges.

    Returns
    -------
    bool
        Whether Apptainer image was created successfully.
    """

    confirm_program_installed(APPTAINER_COMMAND)
    if image.is_file():
        logger.info("Apptainer image already exists, skipping image creation.")
        return True

    if not definition.is_file():
        raise FileNotFoundError(
            f"Could not find Apptainer definition file at "
            f"'{definition}'."
        )

    args: list[str | Path] = [APPTAINER_COMMAND, "build"]
    if fakeroot:
        args.append("--fakeroot")

    args.extend([image, definition])
    process = subprocess.run(args, check=True)
    return process.returncode == 0


def construct_apptainer_exec_args(
        apptainer_sif: Path,
        command: list[str | Path],
        binds: Iterable[str] | None = None,
        cwd: Path | None = None,
        working_dir: Path | None = None,
        contain_all: bool = True,
        clean_env: bool = False,
) -> list[str | Path]:
    """Construct command line arguments for executing a command within an
    Apptainer.

    Parameters
    ----------
    apptainer_sif
        Apptainer image to execute command within.
    command
        Command to execute.
    binds
        (Optional) Paths to bind-mount into the container.
    cwd
        (Optional) Directory to use as current working directory for commands
        run in container.
    working_dir
        (Optional) Use the given directory for isolated
        ``/tmp`` and ``$HOME``.

        When not specified, Apptainer uses the host ``/tmp`` and ``$HOME``
        within the container.

        **Note:** When True, implicitly sets the ``--contain`` flag if
        ``contain_all`` is False, since a contain flag is required for
        ``--workdir`` to have any effect.
    contain_all
        (Optional) Whether to isolate the container from the host system
        across filesystems, processes (PID), inter-process communication (IPC),
        and environment variables.
    clean_env
        (Optional) Whether to use a clean environment within the Apptainer.

        Only relevant when ``contain_all`` is False, as the ``--contain_all``
        flag implicitly uses ``--clean-env``.

    Returns
    -------
    list[str | Path]
        Apptainer exec command line arguments.

    Raises
    ------
    NotADirectoryError
        If ``cwd`` or ``working_dir`` are assigned paths that are not existing
        directories.
    FileNotFoundError
        If ``apptainer_sif`` is assigned a path that is not an existing file.
    """

    confirm_program_installed(APPTAINER_COMMAND)
    args: list[str | Path] = [APPTAINER_COMMAND, "exec"]
    if contain_all:
        args.append("--containall")
    elif clean_env:
        args.append("--cleanenv")

    if cwd:
        if not cwd.is_dir():
            raise NotADirectoryError("`cwd` directory must exist.")

        args.extend(["--cwd", cwd])

    if working_dir:
        if not working_dir.is_dir():
            raise NotADirectoryError("`working_dir` directory must exist.")

        # Working dir only works when --contain or --containall flags are used
        if not contain_all:
            args.append("--contain")

        args.extend(["--workdir", working_dir])

    for bind in (binds or []):
        args.extend(["--bind", bind])

    if not apptainer_sif.is_file():
        raise FileNotFoundError("`apptainer_sif` file must exist.")

    args.append(apptainer_sif)
    args.extend(command)
    return args
