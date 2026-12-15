import logging
from pathlib import Path

from cluster_utils.workflow import ComputeWorkflow, FullWorkflow, LoginWorkflow

logger = logging.getLogger(Path(__file__).name)


class CustomFullWorkflow(FullWorkflow):
    @classmethod
    def project_name(cls) -> str:
        raise NotImplementedError("Must set 'project_name'.")

    @classmethod
    def login_workflow(cls) -> type[LoginWorkflow]:
        raise NotImplementedError(
            "Must create and assign class inheriting from `LoginWorkflow`."
        )

    @classmethod
    def compute_workflow(cls) -> type[ComputeWorkflow]:
        raise NotImplementedError(
            "Must create and assign class inheriting from `ComputeWorkflow`."
        )


def main():
    CustomFullWorkflow.perform_workflow()


if __name__ == "__main__":
    main()
