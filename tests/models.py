"""Database represenation of an object."""

from datetime import datetime
from typing import List, Optional

from odmantic import EmbeddedModel, Field, Index, Model

from fastapi_sdk.utils.model import ShortUUID, ShortUUIDType
from tests.constants import ProjectStatusOptions, TaskStatusOptions


class AccountModel(Model):
    """Account model"""

    created_at: datetime
    updated_at: datetime
    created_by: Optional[str] = Field(default=None)
    updated_by: Optional[str] = Field(default=None)
    uuid: ShortUUIDType = Field(default_factory=lambda: ShortUUID.generate("acc"))
    name: Optional[str] = Field(default=None)
    deleted: bool = False
    projects: Optional[List["ProjectModel"]] = Field(default=None)

    model_config = {
        "indexes": lambda: [
            Index(AccountModel.uuid, unique=True),
        ]
    }


class ProjectModel(Model):
    """Project model"""

    created_at: datetime
    updated_at: datetime
    uuid: ShortUUIDType = Field(default_factory=lambda: ShortUUID.generate("prj"))
    account_id: str
    name: Optional[str] = Field(default=None)
    deleted: bool = False
    account: Optional["AccountModel"] = Field(default=None)
    tasks: Optional[List["TaskModel"]] = Field(default=None)
    latest_task: Optional["TaskModel"] = Field(default=None)
    status: Optional[ProjectStatusOptions] = ProjectStatusOptions.ACTIVE

    model_config = {
        "indexes": lambda: [
            Index(ProjectModel.uuid, unique=True),
        ]
    }


class AssigneeModel(EmbeddedModel):
    """Assignee model

    This is an embedded model that is used to represent the assignee of a task.

    - uuid: The uuid of the assignee.
    - name: The name of the assignee.
    - email: The email of the assignee.
    """

    uuid: str
    name: str
    email: str


class TaskModel(Model):
    """Task model"""

    created_at: datetime
    updated_at: datetime
    uuid: ShortUUIDType = Field(default_factory=lambda: ShortUUID.generate("tsk"))
    account_id: str
    project_id: str
    assignees: Optional[List[AssigneeModel]] = Field(default=[])
    name: str
    description: Optional[str] = Field(default=None)
    status: Optional[TaskStatusOptions] = TaskStatusOptions.TO_DO
    due_date: Optional[datetime] = Field(default=None)
    deleted: bool = False
    account: Optional["AccountModel"] = Field(default=None)
    project: Optional["ProjectModel"] = Field(default=None)

    model_config = {
        "indexes": lambda: [
            Index(TaskModel.uuid, unique=True),
        ]
    }


class BranchModel(Model):
    """Branch model, used to test unique fields (``name`` scoped by ``parent_id``)."""

    created_at: datetime
    updated_at: datetime
    uuid: ShortUUIDType = Field(default_factory=lambda: ShortUUID.generate("brn"))
    parent_id: str
    parent_type: Optional[str] = Field(default=None)
    name: Optional[str] = Field(default=None)
    reference: Optional[str] = Field(default=None)
    number: Optional[int] = Field(default=None)
    deleted: bool = False
