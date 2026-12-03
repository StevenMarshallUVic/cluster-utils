import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(Path(__file__).name)


def create_image_from_definition(definition: Path, image: Path) -> bool:
    """Create Apptainer image from an Apptainer definition file.

    Parameters
    ----------
    definition
        Apptainer definition file.
    image
        Where Apptainer image should be created.

    Returns
    -------
    bool
        Whether Apptainer image was created successfully.
    """

    if image.is_file():
        logger.info("Apptainer image already exists, skipping image creation.")
        return True

    if not definition.is_file():
        raise FileNotFoundError(
            f"Could not find Apptainer definition file at "
            f"'{definition}'."
        )

    process = subprocess.run(
        ["apptainer", "build", definition, image],
        check=True,
    )
    return process.returncode == 0
