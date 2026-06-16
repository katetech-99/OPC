from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from itertools import count
from queue import Queue
from threading import Condition, Lock, Thread
from typing import Any


TaskPayload = str
TaskHandler = Callable[["ActorTask"], str]
CompletionHandler = Callable[[str], None]
RuntimeEventHandler = Callable[["ActorRuntime"], None]


class ActorRuntimeCancelled(Exception):
    pass


@dataclass(slots=True)
class ActorTask:
    task_id: str
    employee: str
    title: str
    payload: TaskPayload
    metadata: dict[str, Any] = field(default_factory=dict)
    on_complete: CompletionHandler | None = None


@dataclass(slots=True)
class ActorTaskState:
    queued: list[str] = field(default_factory=list)
    running: str | None = None
    completed: list[str] = field(default_factory=list)


class EmployeeActor:
    def __init__(
        self,
        *,
        name: str,
        handler: TaskHandler,
        runtime: ActorRuntime,
    ) -> None:
        self.name = name
        self._handler = handler
        self._runtime = runtime
        self._queue: Queue[ActorTask | None] = Queue()
        self._thread = Thread(target=self._run, name=f"employee-{name}", daemon=True)
        self._lock = Lock()
        self._state = ActorTaskState()

    def start(self) -> None:
        self._thread.start()

    def submit(self, task: ActorTask) -> None:
        with self._lock:
            self._state.queued.append(task.task_id)
        self._runtime.notify_changed()
        self._queue.put(task)

    def stop(self) -> None:
        self._queue.put(None)

    def join(self) -> None:
        self._thread.join()

    def snapshot(self) -> ActorTaskState:
        with self._lock:
            return ActorTaskState(
                queued=list(self._state.queued),
                running=self._state.running,
                completed=list(self._state.completed),
            )

    def _mark_started(self, task: ActorTask) -> None:
        with self._lock:
            if task.task_id in self._state.queued:
                self._state.queued.remove(task.task_id)
            self._state.running = task.task_id
        self._runtime.notify_changed()

    def _mark_completed(self, task: ActorTask) -> None:
        with self._lock:
            self._state.running = None
            self._state.completed.append(task.task_id)
        self._runtime.notify_changed()

    def _mark_cancelled(self, task: ActorTask) -> None:
        with self._lock:
            if task.task_id in self._state.queued:
                self._state.queued.remove(task.task_id)
            if self._state.running == task.task_id:
                self._state.running = None
        self._runtime.notify_changed()

    def _run(self) -> None:
        while True:
            task = self._queue.get()
            if task is None:
                self._queue.task_done()
                return

            if self._runtime.is_cancelled():
                self._mark_cancelled(task)
                self._runtime.skip_task()
                self._queue.task_done()
                continue

            self._mark_started(task)
            self._runtime.run_task(self, task)
            self._mark_completed(task)
            self._queue.task_done()


class ActorRuntime:
    def __init__(
        self,
        handlers: Mapping[str, TaskHandler],
        *,
        on_change: RuntimeEventHandler | None = None,
    ) -> None:
        self._condition = Condition()
        self._task_counter = count(1)
        self._pending_tasks = 0
        self._failures: list[BaseException] = []
        self._on_change = on_change
        self._cancelled = False
        self._actors = {
            name: EmployeeActor(name=name, handler=handler, runtime=self)
            for name, handler in handlers.items()
        }

    def start(self) -> None:
        for actor in self._actors.values():
            actor.start()

    def stop(self) -> None:
        self.cancel()
        for actor in self._actors.values():
            actor.stop()
        for actor in self._actors.values():
            actor.join()

    def cancel(self) -> None:
        with self._condition:
            self._cancelled = True
            self._condition.notify_all()

    def is_cancelled(self) -> bool:
        with self._condition:
            return self._cancelled

    def submit(
        self,
        employee: str,
        *,
        title: str,
        payload: TaskPayload,
        metadata: dict[str, Any] | None = None,
        on_complete: CompletionHandler | None = None,
    ) -> ActorTask:
        with self._condition:
            if self._cancelled:
                raise ActorRuntimeCancelled("Actor runtime is cancelled.")
            self._pending_tasks += 1

        actor = self._actors[employee]
        task = ActorTask(
            task_id=f"{employee}-{next(self._task_counter):04d}",
            employee=employee,
            title=title,
            payload=payload,
            metadata=metadata or {},
            on_complete=on_complete,
        )
        actor.submit(task)
        return task

    def run_task(self, actor: EmployeeActor, task: ActorTask) -> None:
        try:
            result = actor._handler(task)
            if task.on_complete is not None and not self.is_cancelled():
                task.on_complete(result)
        except ActorRuntimeCancelled:
            self.cancel()
        except BaseException as exc:
            with self._condition:
                self._failures.append(exc)
                self._condition.notify_all()
        finally:
            with self._condition:
                self._pending_tasks -= 1
                self._condition.notify_all()

    def skip_task(self) -> None:
        with self._condition:
            self._pending_tasks -= 1
            self._condition.notify_all()

    def wait_until_idle(self) -> None:
        with self._condition:
            while (
                self._pending_tasks > 0 and not self._failures and not self._cancelled
            ):
                self._condition.wait()
            if self._cancelled:
                raise ActorRuntimeCancelled("Actor runtime is cancelled.")
            if self._failures:
                raise RuntimeError("Employee actor task failed.") from self._failures[0]

    def snapshot(self) -> dict[str, ActorTaskState]:
        return {name: actor.snapshot() for name, actor in self._actors.items()}

    def notify_changed(self) -> None:
        if self._on_change is not None:
            self._on_change(self)

    def task_board_markdown(self) -> str:
        lines = ["# Actor Task Board", ""]
        for name, state in sorted(self.snapshot().items()):
            lines.append(f"## {name}")
            lines.append(f"- Running: {state.running or '(idle)'}")
            lines.append(
                "- Queued: " + (", ".join(state.queued) if state.queued else "(empty)")
            )
            lines.append(
                "- Completed: "
                + (", ".join(state.completed) if state.completed else "(none)")
            )
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"
