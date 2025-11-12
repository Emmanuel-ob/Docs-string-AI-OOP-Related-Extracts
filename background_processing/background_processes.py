import gc
import threading
import time
from concurrent.futures import Future, ProcessPoolExecutor

from abstracted.config import Config
from abstracted.logger import get_logger

log = get_logger(__name__)


class BackgroundProcessMgr:
    _instance = None
    _executor = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)

            cls._instance._running_futures = set()
            cls._instance._shutdown_event = threading.Event()
            cls._instance._lock = threading.Lock()

        return cls._instance

    def __init__(self):
        if not hasattr(self, "_lock"):
            self._running_futures = set()
            self._shutdown_event = threading.Event()
            self._lock = threading.Lock()

    @property
    def executor(self):
        """Get the executor"""
        if self._executor is None:
            max_workers = Config.BACKGROUND_PROCESS_MAX_WORKERS
            max_tasks_per_child = Config.BACKGROUND_MAX_TASKS_PER_CHILD
            log.debug(
                f"Creating ProcessPoolExecutor: {max_workers=} and {max_tasks_per_child=}"
            )
            self._executor = ProcessPoolExecutor(
                max_workers=max_workers,
                max_tasks_per_child=max_tasks_per_child,
            )
        return self._executor

    def submit(self, fn, *args, **kwargs):
        """Submit a task and track the future for potential cancellation"""
        if self._shutdown_event and self._shutdown_event.is_set():
            raise RuntimeError("TaskManager is shutting down, cannot submit new tasks")

        future = self.executor.submit(fn, *args, **kwargs)

        with self._lock:
            self._running_futures.add(future)

        def cleanup(fut: Future):
            """Cleanup completed futures"""
            if any(
                getattr(handler, "stream", None)
                and not getattr(handler.stream, "closed", False)
                for handler in log.handlers
            ):
                log.debug(f"BackgroundProcessMgr: Future completed: {fut}")
            with self._lock:
                self._running_futures.discard(fut)

            try:
                gc.collect()
            except Exception as e:
                log.warning(f"BackgroundProceesMgr cleanup: GC collection failed: {e}")

        future.add_done_callback(cleanup)
        return future

    def shutdown(self, wait: bool = True, timeout: int = 30, poll_interval: int = 1):
        """
        Shutdown with optional timeout and cancellation

        Args:
            wait: Whether to wait for tasks to complete
            timeout: Maximum time to wait before forcing shutdown
            poll_interval: Interval in seconds between checks for completion
        """
        log.info(
            f"Starting background task manager shutdown (wait={wait}, timeout={timeout}, poll_interval={poll_interval})"
        )

        if self._executor is None:
            return

        self._shutdown_event.set()

        if not wait:
            log.debug("Immediate shutdown - cancelling all running futures")
            self._cancel_all_futures()
            self._executor.shutdown(wait=False)
            self._executor = None
            log.info("Background task manager shutdown completed (immediate)")
            return

        log.debug("Graceful shutdown with timeout")
        start_time = time.time()

        while self._running_futures and (time.time() - start_time) < timeout:
            log.info(
                f"Waiting for {len(self._running_futures)} background tasks to complete..."
            )
            time.sleep(poll_interval)

        has_pending = bool(self._running_futures)

        if has_pending:
            log.warning(
                f"Timeout exceeded, cancelling {len(self._running_futures)} remaining tasks"
            )
            self._cancel_all_futures()

        wait_for_executor = not has_pending
        if not wait_for_executor:
            log.debug("Skipping executor wait due to pending tasks after timeout")

        self._executor.shutdown(wait=wait_for_executor)
        self._executor = None
        log.info("Background task manager shutdown completed")

    def _cancel_all_futures(self):
        """Cancel all running futures"""
        with self._lock:
            for future in list(self._running_futures):
                if not future.done():
                    log.info(f"Cancelling future: {future}")
                    future.cancel()
            self._running_futures.clear()

    def force_shutdown(self):
        """Emergency shutdown - cancel everything immediately"""
        log.warning("Force shutdown requested - cancelling all tasks immediately")
        self.shutdown(wait=False)


_background_process_mgr: BackgroundProcessMgr | None = None


def get_background_process_mgr():
    """Get the background process manager."""
    global _background_process_mgr
    if _background_process_mgr is None:
        _background_process_mgr = BackgroundProcessMgr()
    return _background_process_mgr
