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
            "Must create class inheriting from `LoginWorkflow` "
            "and assign type."
        )

    @classmethod
    def compute_workflow(cls) -> type[ComputeWorkflow]:
        raise NotImplementedError(
            "Must create class inheriting from `ComputeWorkflow` "
            "and assign type."
        )
