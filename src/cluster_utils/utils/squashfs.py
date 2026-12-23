"""Methods for interacting with SquashFS.

For more information, see SquashFS documentation at:
https://docs.kernel.org/filesystems/squashfs.html
"""

import logging
import subprocess
from enum import StrEnum
from pathlib import Path

from cluster_utils.utils import SubprocessRunError, confirm_program_installed
from cluster_utils.utils.slurm import get_slurm_cpus_per_task

logger = logging.getLogger(Path(__file__).name)

MKSQUASHFS_COMMAND = "mksquashfs"
UNSQUASHFS_COMMAND = "unsquashfs"
SQUASHFUSE_COMMAND = "squashfuse"


class SquashFSCompressionType(StrEnum):
    """Compression algorithms supported by SquashFS."""

    GZIP = "gzip"
    LZO = "lzo"
    LZ4 = "lz4"
    XZ = "xz"
    ZLIB = "zlib"
    ZSTD = "zstd"


def create_squashfs(
        source_dir: Path,
        output_file: Path,
        compression: SquashFSCompressionType = SquashFSCompressionType.GZIP,
        block_size: int | str = "128K",
        processors: int | None = None,
        no_append: bool = True,
        all_root: bool = True,
        no_progress: bool = True,
) -> bool:
    """Creates a SquashFS filesystem image from a source directory.

    Parameters
    ----------
    source_dir
        Directory to compress.
    output_file
        Where to write created .squashfs file.
    compression
        Compression algorithm to use.
    no_append
        Whether to append to existing filesystem.
    all_root
        Whether to make all files owned by root.
    block_size
        Set data block size, in bytes.
        Optionally a suffix of K (Kbytes) or M (Mbytes) can be given.
    processors
        Number of threads to use.
    no_progress
        Whether to hide bar that shows build progress.

    Returns
    -------
    bool
        Whether SquashFS file was created successfully.
    """

    processors = processors or get_slurm_cpus_per_task() or 1
    if processors < 1:
        raise ValueError(f"'{processors=}' must be at least 1.")

    confirm_program_installed(MKSQUASHFS_COMMAND)
    args = [
        MKSQUASHFS_COMMAND, source_dir, output_file,
        "-comp", compression,
        "-b", str(block_size),
        "-processors", str(processors),
    ]
    if no_append:
        args.append("-noappend")
    if all_root:
        args.append("-all-root")
    if no_progress:
        args.append("-no-progress")

    logger.info("Creating SquashFS image at '%s'...", output_file)
    process = subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if process.returncode != 0:
        raise SubprocessRunError("SquashFS image creation", process)

    logger.info("SquashFS image created successfully!")
    return True


def extract_squashfs(
        sqfs_image: Path,
        destination: Path,
        processors: int | None = None,
) -> None:
    """Extract a SquashFS image into a directory.

    Parameters
    ----------
    sqfs_image
        Image to extract.
    destination
        Directory to extract contents of image into.
    processors
        Number of threads to use.
    """

    processors = processors or get_slurm_cpus_per_task() or 1
    if processors < 1:
        raise ValueError(f"'{processors=}' must be at least 1.")

    confirm_program_installed(UNSQUASHFS_COMMAND)

    if not sqfs_image.is_file():
        raise FileNotFoundError(f"SquashFS image not found at: {sqfs_image}")
    if destination.is_file():
        raise ValueError("Destination must be a directory.")
    if destination.is_dir():
        if any(destination.iterdir()):
            raise FileExistsError("Destination directory must be empty.")

        destination.rmdir()

    process = subprocess.run(
        [
            UNSQUASHFS_COMMAND,
            "-no-progress",
            "-processors", str(processors),
            "-d", destination,
            sqfs_image,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if process.returncode != 0:
        raise SubprocessRunError("SquashFS image extraction", process)

    if not destination.is_dir():
        raise RuntimeError(
            "SquashFS image extraction failed. "
            f"Destination directory not found at '{destination}'."
        )


def squashfuse_mount(squashfs_image: Path, mount_dir: Path) -> bool:
    """Mount a SquashFS filesystem image to a directory using squashfuse.

    Parameters
    ----------
    squashfs_image
        Image to mount.
    mount_dir
        Where to mount image to.

    Returns
    -------
    bool
        Whether image was successfully mounted.
    """

    confirm_program_installed(SQUASHFUSE_COMMAND)

    if not squashfs_image.is_file():
        raise FileNotFoundError(
            "Cannot mount SquashFS image that does not exist."
        )

    mount_dir.mkdir(parents=True, exist_ok=True)
    logger.info("Mounting SquashFS image to '%s'...", mount_dir)
    process = subprocess.run(
        [
            SQUASHFUSE_COMMAND, squashfs_image, mount_dir,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if process.returncode != 0:
        raise SubprocessRunError("SquashFS image mounting", process)

    logger.info("SquashFS image mounted successfully!")
    return True
