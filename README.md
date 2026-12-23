# cluster-utils
Utilities for working with Digital Research Alliance of Canada clusters.

## Quickstart Guide
1. Create virtual environment.
   - On cluster: 
     - `module load StdEnv/2023 python/3.13.2 && virtualenv --no-download .venv && source .venv/bin/activate`
   - If `virtualenv` command gives errors, you can instead use:
     - `module load StdEnv/2023 python/3.13.2 && python -m venv .venv && source .venv/bin/activate`
2. Install this repository as a python package:
    - `pip install git+https://github.com/StevenMarshallUVic/cluster-utils.git`
3. Run command `cluster-init` to initialize the project file structure.
   - Use `-h`/`--help` flag to see explanation of arguments.
4. Adjust `pyproject.toml` and `src/cluster_workflow.py` to implement your given workflow.
5. Run command `cluster-update` while virtual environment is sourced to install login python package requirements specified in `pyproject.toml`.
6. Run command `cluster-run <args>` to submit a run.
   - Use `-h`/`--help` flag to see explanation of arguments.

## Notes
- Minimum compatible Lmod module is `StdEnv/2023`.
  - This means that all Python code should be written to be compatible with `Python 3.13.2`.

## Useful Utilities
- The `utils.apptainer` module contains the `construct_apptainer_exec_args()` method, which helps construct subprocess arguments for executing commands within an Apptainer

## Troubleshooting
- My run keeps stalling at `Zipping results...` or `Creating '<name>' results zip...`
  - Due to Slurm resource limits, the data you are trying to zip may require more time or memory than is allowed to be used on a login node.
  - To solve this issue, enter an interactive job with enough memory allocated to zip the data that was failing on the login node, and start a run as normal.
    - For example: `salloc --time=3:00:00 --mem-per-cpu=24G --cpus-per-task=8 --account=def-<account>`

- If one or more Slurm jobs are consistently failing, use the `seff` and `sacct` commands to investigate the resource usage of the Slurm jobs.
  - If a job is running out of memory, you can resubmit the job with a greater memory allocation using the `-<stage>-memory <memory_amount>` flag.
    - See `cluster-run -h` for more details.
  - If a job is running out of time, you can resubmit the job with a greater time allocation or smaller batch size using the `-<stage>-time <time_amount>` and  `-<stage>-batch-size <batch_size>` flags, respectively.
    - See `cluster-run -h` for more details.
