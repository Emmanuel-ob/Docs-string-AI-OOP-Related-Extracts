import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

from gqa.config import Config
from gqa.logger import get_logger, log_and_alert
from gqa.machine_info import get_machine_id_info
from gqa.supervision.db.abstract import AbstractSupervisionDb, FilterCondition
from gqa.supervision.models.application import UserId
from gqa.supervision.models.ml_ops import (
    DataFeedRunMode,
    MlOpsEvent,
    MlOpsEventTaskStatus,
    MlOpsEventWithId,
    OpsType,
    Task,
    TaskInputData,
    TaskStatus,
    TaskWithId,
)

log = get_logger(__name__)


# TODO convert to Pydantic model


class MlOpsTaskManager:
    """
    A class to record ML Ops tasks in the database.
    """

    def __init__(self, db: AbstractSupervisionDb):
        """
        Initialize the MlOpsTaskRecorder.

        Args:
            db: The database connection.
        """
        self.db = db
        self.task_id = None
        self.ops_type = None
        self.ml_ops_id = None
        self.initiator_user_id = None

        log.debug("MlOpsTaskRecorder __init__ completed")

    def get_task_id_str(self):
        """
        Get the task ID.
        """
        if not self.task_id:
            raise ValueError("Task ID not set. Cannot get task ID.")
        return str(self.task_id)

    async def _get_ml_ops_events(
        self,
        limit: int | None = None,
        offset: int | None = None,
        filters: list[FilterCondition] | None = None,
    ) -> tuple[list[MlOpsEventWithId], int]:
        """
        Retrieve ML Ops from the database.

        Args:
            limit: The maximum number of ML Ops to retrieve.
            offset: The offset for pagination.
            filters: The filters to apply to the query.

        Returns
            A tuple of a list of ML Ops and record count.
        """
        log.debug(f"get_ml_ops {limit=}, {offset=}, {filters=}")
        return await self.db.get_ml_ops_events(limit, offset, filters or [])

    async def _get_ml_ops_event(self):
        """
        Retrieve ML Ops from the database based on ID.

        Returns:
            The retrieved ML Ops.
        """
        log.debug("get_ml_ops")

        if not self.ml_ops_id:
            raise ValueError("ML Ops ID not set. Cannot get ML Ops event.")
        ml_ops_event = await self.db.get_ml_ops_event(self.ml_ops_id)
        if not ml_ops_event:
            raise ValueError(f"ML Ops with ID {self.ml_ops_id} not found.")

        log.debug(f"Retrieved ML Ops with ID: {self.ml_ops_id}")
        return ml_ops_event

    async def _create_ml_ops_event(self, details: dict[str, Any] | None = None):
        """
        Create a new ML Ops event in the database.

        Returns:
            The created ML Ops.
        """
        log.debug("create_ml_ops")

        if not self.initiator_user_id:
            raise ValueError("Initiator ID not set. Cannot create ML Ops Event")
        if not self.ops_type:
            raise ValueError("Task Type not set. Cannot create ML Ops Event")

        now = datetime.now(timezone.utc)
        ml_ops_input = MlOpsEvent(
            initiator_user_id=self.initiator_user_id,
            operation_type=self.ops_type,
            details=details or {},
            created_at=now,
            updated_at=now,
            task_id=self.task_id,
        )

        ml_ops_event = await self.db.upsert_ml_ops_event(ml_ops_input)
        self.ml_ops_id = ml_ops_event.id
        log.debug(f"Created ML Ops with ID: {self.ml_ops_id}")

        return ml_ops_event

    async def _add_task_id_to_ml_ops_event(self):
        """
        Add the task ID to the ML Ops event.
        """
        if not self.ml_ops_id:
            raise ValueError("ML Ops ID not set. Cannot add task ID to ML Ops event.")
        if not self.task_id:
            raise ValueError("Task ID not set. Cannot add task ID to ML Ops event.")
        await self.db.update_ml_ops_event(self.ml_ops_id, {"task_id": self.task_id})

    def _ml_ops_event_task_is_overdue(
        self,
        task_with_status: Task | TaskWithId | MlOpsEventTaskStatus,
    ) -> bool:
        """Check if an ML Ops event task has timed out."""
        allowance = timedelta(minutes=Config.ML_OPS_EVENT_TASK_TIMEOUT)
        return datetime.now(timezone.utc) > (task_with_status.created_at + allowance)

    async def _has_running_ml_ops_event_task(self) -> bool:
        """
        Check if there is a running ML Ops event task.

        Returns:
            True if there is a running ML Ops event, False otherwise.
        """
        log.debug("has_running_ml_ops_event")

        if not self.ops_type:
            raise ValueError("Ops Type not set. Cannot check for running ML Ops event.")
        if self.ops_type in Config.NON_MUTUALLY_EXCL_ML_OPS_EVENTS:
            return False

        _result = await self.db.get_ml_ops_event_tasks_status(self.ops_type)
        tasks_with_status, count = _result
        log.debug(f"Found {count} running tasks {self.ops_type=}")

        overdue = [
            task
            for task in tasks_with_status
            if self._ml_ops_event_task_is_overdue(task)
        ]

        if Config.ML_OPS_FLAG_OVERDUE_TASKS:
            if overdue:
                log.error(f"Flagging {len(overdue)} overdue tasks: {overdue}")
                raise ValueError(
                    f"Found {len(overdue)} overdue ML Ops events that needs to be killed manually "
                    f"before another task of the same type can be started."
                )

        if Config.ML_OPS_IGNORE_OVERDUE_TASKS:
            tasks_with_status = [
                t
                for t in tasks_with_status
                if not self._ml_ops_event_task_is_overdue(t)
            ]
            count = len(tasks_with_status)

        log.debug(f"Has running ML Ops events: {tasks_with_status}")

        return count > 0

    async def _get_last_trace_and_score_ids(self):
        """
        Retrieve the last trace and score from the database.

        Returns:
            A tuple containing the last trace_id and score_id.
        """
        log.debug("get_last_trace_and_score")

        last_trace = await self.db.get_last_trace()
        last_score = await self.db.get_last_score()

        last_trace_id = last_trace.id if last_trace else None
        last_score_id = last_score.id if last_score else None

        return last_trace_id, last_score_id

    async def _get_tasks(
        self,
        limit: int | None = None,
        offset: int | None = None,
        filters: list[FilterCondition] | None = None,
    ) -> tuple[list[TaskWithId], int]:
        """
        Retrieve tasks from the database.

        Args:
            limit: The maximum number of tasks to retrieve.
            offset: The offset for pagination.
            filters: The filters to apply to the query.

        Returns:
            A tuple of a list of tasks and record count.
        """
        log.debug(f"get_tasks {limit=}, {offset=}, {filters=}")
        tasks_response = await self.db.get_tasks(limit, offset, filters or [])

        return tasks_response

    async def _get_task(self):
        """
        Retrieve a task from the database.

        Returns:
            The retrieved task.
        """
        log.debug("get_task")

        if not self.task_id:
            raise ValueError("Task ID not set. Cannot get task.")
        task = await self.db.get_task(self.task_id)
        if not task:
            raise ValueError(f"Task with ID {self.task_id} not found.")

        log.debug(f"Retrieved Task with ID: {self.task_id}")
        return task

    async def _create_task(self, task_data: TaskInputData):
        """
        Create a new task in the database.

        Args:
            task_data: The data for the task.

        Returns:
            The created task.
        """
        log.debug(f"create_task {task_data}")

        if not self.ml_ops_id:
            raise ValueError("ML Ops ID not set. Cannot create task.")
        if not self.ops_type:
            raise ValueError("Task Type is not set. Cannot create task.")

        task_input = Task(
            ml_operation_id=self.ml_ops_id,
            status=task_data.status,
            details=task_data.details,
            started_at=datetime.now(timezone.utc),
            stopped_at=None,
            created_at=datetime.now(timezone.utc),
        )
        task = await self.db.upsert_task(task_input)
        if not task:
            raise ValueError("Failed to create Task.")

        self.task_id = task.id
        log.debug(f"Created Task with ID: {self.task_id}")

        return task

    async def started(
        self,
        details: dict[str, Any],
        ops_type: OpsType,
        initiator_user_id: UserId,
    ):
        """
        Record the start of a task.

        Args:
            details: The input data associated with the start event.
            ops_type: The type of the operation.
            initiator_user_id: The ID of the user who initiated the task.
        """
        log.debug(f"started {details=}, {ops_type=}")

        task_input = TaskInputData(
            status=TaskStatus.STARTED,
            details={
                "host": get_machine_id_info(),
                "user": initiator_user_id,
            },
        )

        self.ops_type = ops_type
        self.initiator_user_id = initiator_user_id

        # Acquire database-level lock to prevent race conditions
        await self.db.acquire_ml_ops_task_lock(self.ops_type)

        try:
            if await self._has_running_ml_ops_event_task():
                raise ValueError(
                    f"Cannot start task: there is already a running task "
                    f"of type {self.ops_type}"
                    "Please wait for the task to finish or kill it manually."
                )

            if self.ops_type == OpsType.ML_OPS_DATAFEED:
                task_input.details.update(
                    {"mode": details.get("mode", DataFeedRunMode.DELTA)}
                )

                trace_id, score_id = await self._get_last_trace_and_score_ids()
                details.update(
                    {
                        "last_trace_id_before": trace_id,
                        "last_score_id_before": score_id,
                    }
                )

            await self._create_ml_ops_event(details=details)
            await self._create_task(task_input)
            await self._add_task_id_to_ml_ops_event()

        finally:
            # Always release the lock, even if an error occurred
            await self.db.release_ml_ops_task_lock(self.ops_type)

        return self

    async def update(
        self,
        details: dict[str, Any] | None = None,
    ):
        """
        Update the MlOpsEvent of a task (E.g. whilst in progress).

        Args:
            details: The details to be added.
        """
        log.debug(f"Updating MlOpsEvent for task {self.task_id=}")

        ml_ops_event = await self._get_ml_ops_event()

        if details:
            ml_ops_event.details.update(details)

        await self.db.update_ml_ops_event(
            ml_ops_event.id,
            {
                "details": ml_ops_event.details,
                "updated_at": datetime.now(timezone.utc),
            },
        )

    async def finished(
        self,
        details: dict[str, Any] | None = None,
    ):
        """
        Record the completion of a task (and its MLOpsEvent).

        Args:
            details: The details to be added.
        """
        details = details or {}

        if not self.task_id:
            log.error(f"Task ID is not set {self.task_id=} {details=}")
            raise ValueError("Task ID is not set. Cannot finish task.")

        log.debug(f"Finished MlOpsEvent for task {self.task_id=}")
        now = datetime.now(timezone.utc)

        task_update_dict = {
            "status": TaskStatus.FINISHED,
            "stopped_at": now,
        }

        task_update_task = asyncio.create_task(
            self.db.update_task(self.task_id, task_update_dict)
        )

        if self.ops_type == OpsType.ML_OPS_DATAFEED:
            trace_id, score_id = await self._get_last_trace_and_score_ids()
            details = {
                **details,
                "last_trace_id_after": trace_id,
                "last_score_id_after": score_id,
            }

        await self.update(details=details)

        return await task_update_task

    async def errored(
        self,
        details: dict[str, Any] | None = None,
    ):
        """
        Record an error in a task.

        Args:
            details: The details to be added.
        """
        try:
            if not self.task_id:
                raise ValueError("Task ID is not set. Cannot finish task.")

            log.debug(f"Errored task {self.task_id=}")
            ml_ops_event = await self._get_ml_ops_event()

            if details:
                ml_ops_event.details.update(details)

            now = datetime.now(timezone.utc)

            ml_ops_event_update_dict = {
                "details": ml_ops_event.details,
                "updated_at": now,
            }

            task_update_dict = {
                "stopped_at": now,
                "status": TaskStatus.ERRORED,
            }

            _, task = await asyncio.gather(
                self.db.update_ml_ops_event(ml_ops_event.id, ml_ops_event_update_dict),
                self.db.update_task(self.task_id, task_update_dict),
            )
            return task

        except Exception as e:
            log_and_alert(
                log,
                "error",
                msg=f"Error during errored task recording: {e}",
            )
            return None

    def to_dict(self):
        """
        Serialize the task manager state.
        """
        return {
            "task_id": self.task_id,
            "ops_type": self.ops_type.value if self.ops_type else None,
            "ml_ops_id": self.ml_ops_id,
            "initiator_user_id": self.initiator_user_id,
        }

    @classmethod
    def from_dict_and_db(cls, db: AbstractSupervisionDb, data: dict[str, Any]):
        """
        Recreate task manager from serialized state.

        Args:
            db: The database connection.
            data: Dictionary containing serialized state.
        """
        instance = cls(db=db)

        instance.task_id = data.get("task_id")
        instance.ml_ops_id = data.get("ml_ops_id")
        instance.initiator_user_id = data.get("initiator_user_id")

        if ops_type_value := data.get("ops_type"):
            try:
                instance.ops_type = OpsType(ops_type_value)
            except ValueError:
                raise ValueError(f"Invalid ops_type: {ops_type_value}")
        else:
            instance.ops_type = None

        return instance
