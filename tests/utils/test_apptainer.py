import os
import subprocess
from pathlib import Path

import pytest

from cluster_utils.utils import apptainer

_TEST_RUNSCRIPT_OUTPUT = "Container is working!"
_TEST_DEFINITION: str = f"""Bootstrap: docker
From: alpine:latest

%post
    echo "Build step executed successfully"

%runscript
    echo "{_TEST_RUNSCRIPT_OUTPUT}"
"""


def test_definition_file_from_str(tmp_path):
    # Confirm that created definition file matches expected contents
    with apptainer.definition_file_from_str(_TEST_DEFINITION) as def_file:
        assert def_file.read_text(encoding="utf-8") == _TEST_DEFINITION


def test_create_image_from_definition(tmp_path):
    image_path = tmp_path / "test.sif"

    # Confirm image does not exist before creation
    assert not image_path.is_file()
    with apptainer.definition_file_from_str(_TEST_DEFINITION) as def_file:
        apptainer.create_image_from_definition(def_file, image_path)

    # Confirm image was created
    assert image_path.is_file()

    # Confirm that image definition file matches input definition
    assert subprocess.run(
        ["apptainer", "inspect", "--deffile", image_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout == _TEST_DEFINITION

    # Confirm that runscript was installed properly
    assert subprocess.run(
        ["apptainer", "run", image_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout.strip() == _TEST_RUNSCRIPT_OUTPUT.strip()


def test_construct_apptainer_exec_args(tmp_path):
    image_path = tmp_path / "test.sif"

    # Confirm image does not exist before creation
    assert not image_path.is_file()
    with apptainer.definition_file_from_str(_TEST_DEFINITION) as def_file:
        apptainer.create_image_from_definition(def_file, image_path)

    # Confirm image was created
    assert image_path.is_file()

    # Confirm that produced args are valid
    assert subprocess.run(
        args=apptainer.construct_apptainer_exec_args(
            image_path,
            ["true"],
        ),
        check=True,
    ).returncode == 0

    # Confirm that by default the working directory is the user's home
    assert subprocess.run(
        args=apptainer.construct_apptainer_exec_args(
            image_path,
            ["pwd"],
            cwd=None,
            contain_all=False,
        ),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout.strip() == os.getcwd()

    # Confirm that cwd changes working directory
    current_dir = tmp_path / "current"
    current_dir.mkdir()
    assert subprocess.run(
        args=apptainer.construct_apptainer_exec_args(
            image_path,
            ["pwd"],
            cwd=current_dir,
            contain_all=False,
        ),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout.strip() == str(current_dir)

    env_var_name = "TEST_ENV_VAR"
    env_var_value = "Hello world!"
    try:
        os.putenv(env_var_name, env_var_value)

        # Confirm that environment vars are present in container by default
        assert subprocess.run(
            args=apptainer.construct_apptainer_exec_args(
                image_path,
                ["printenv", env_var_name],
                clean_env=False,
                contain_all=False,
            ),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        ).stdout.strip() == env_var_value

        # Confirm that clean_env hides environment vars
        assert subprocess.run(
            args=apptainer.construct_apptainer_exec_args(
                image_path,
                ["printenv", env_var_name],
                clean_env=True,
                contain_all=False,
            ),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        ).returncode == 1

        # Confirm that contain_all hides environment vars
        assert subprocess.run(
            args=apptainer.construct_apptainer_exec_args(
                image_path,
                ["printenv", env_var_name],
                contain_all=True,
                clean_env=False,
            ),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        ).returncode == 1
    finally:
        os.unsetenv(env_var_name)

    # Create paths to test bind mounting
    bind_dir = tmp_path / "bound_dir"
    bind_dir.mkdir()
    bound_file = bind_dir / "test.txt"
    bound_file_content = "Hello from bound file!"
    bound_file.write_text(bound_file_content, encoding="utf-8")
    bound_file_mount_path = "/bound/test.txt"

    # Confirm that unbound path does not exist
    assert subprocess.run(
        args=apptainer.construct_apptainer_exec_args(
            image_path,
            [
                "test", "-f", str(bound_file_mount_path),
            ],
        ),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    ).returncode == 1

    # Confirm that bound path exists
    assert subprocess.run(
        args=apptainer.construct_apptainer_exec_args(
            image_path,
            [
                "test", "-f", bound_file_mount_path,
            ],
            binds=[f"{bound_file}:{bound_file_mount_path}"],
        ),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    ).returncode == 0

    # Create tmp dir for use as working directory
    working_dir = tmp_path / "work"
    working_tmp_dir = working_dir / "tmp"
    working_tmp_dir.mkdir(parents=True)
    working_tmp_file = working_tmp_dir / "test_tmp_file.txt"
    working_tmp_file_contents = "Hello from tmp!"
    working_tmp_file.write_text(working_tmp_file_contents, encoding="utf-8")
    container_tmp_file = "/" + str(working_tmp_file.relative_to(working_dir))

    # Confirm that custom tmp dir is not used when contain_all is False
    assert subprocess.run(
        args=apptainer.construct_apptainer_exec_args(
            image_path,
            ["test", "-f", container_tmp_file],
            contain_all=False,
            working_dir=None,
        ),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    ).returncode == 1

    # Confirm that home dir is user's home dir when not contain_all
    assert subprocess.run(
        args=apptainer.construct_apptainer_exec_args(
            image_path,
            ["test", "-f", container_tmp_file],
            contain_all=True,
            working_dir=working_dir,
        ),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).returncode == 0

    # Create path that is confirmed to not exist
    non_existent_path = Path("does_not_exist_dir")
    assert not non_existent_path.exists()

    # Confirm that non-existent cwd raises error
    with pytest.raises(NotADirectoryError):
        apptainer.construct_apptainer_exec_args(
            image_path,
            [],
            cwd=non_existent_path,
        )

    # Confirm that non-existent working_dir raises error
    with pytest.raises(NotADirectoryError):
        apptainer.construct_apptainer_exec_args(
            image_path,
            [],
            working_dir=non_existent_path,
        )

    # Confirm that non-existent apptainer_sif raises error
    with pytest.raises(FileNotFoundError):
        apptainer.construct_apptainer_exec_args(
            non_existent_path,
            [],
        )
