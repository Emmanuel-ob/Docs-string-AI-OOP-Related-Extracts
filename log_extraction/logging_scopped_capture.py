import logging
import uuid
from contextvars import ContextVar

# ContextVar to isolate logs to a single request
request_id_var: ContextVar[str] = ContextVar("request_id", default="")


def make_record_factory(request_id: str):
    """
    Create a custom log record factory that adds a request_id attribute to each log record.
    This allows us to filter logs by request_id later.
    """
    base_factory = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = base_factory(*args, **kwargs)
        record.request_id = request_id
        return record

    return factory


class RequestLogFilter(logging.Filter):
    """
    Custom filter to only allow logs that match the current request_id.
    This is used to ensure that logs captured during a request are only those relevant to that request.
    """

    def __init__(self, logger_names: list[str]):
        self.logger_names = logger_names

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "request_id", "") != request_id_var.get():
            return False
        return True


class LoggerScopedCapture:
    """
    Context manager to capture logs from specified loggers during the execution of a block of code.
    The captured logs are stored in memory and can be retrieved later.
    Args:
        prefixes (list[str]): List of logger prefixes to capture logs from.
        level (int): The logging level to capture. Defaults to logging.WARNING.
    """

    def __init__(self, prefixes, level=logging.WARNING):
        self.prefixes = prefixes
        self.level = level
        self.records = []
        self._handler = None
        self._loggers = []

    def __enter__(self):
        self.records = []

        # Handler that captures records
        class InMemoryHandler(logging.Handler):
            def emit(inner_self, record):  # type: ignore
                if record.levelno >= self.level:
                    self.records.append(record)

        request_id = str(uuid.uuid4())
        request_id_var.set(request_id)
        self._handler = InMemoryHandler()
        self._handler.setLevel(self.level)

        # Attach to matching loggers
        self._handler.addFilter(RequestLogFilter(self.prefixes))

        self.old_factory = logging.getLogRecordFactory()
        logging.setLogRecordFactory(make_record_factory(request_id))
        all_loggers = logging.root.manager.loggerDict
        seen = set()
        for name in list(all_loggers.keys()) + self.prefixes:
            if any(name.startswith(p) for p in self.prefixes):
                logger = logging.getLogger(name)
                if logger.name not in seen:
                    logger.addHandler(self._handler)
                    seen.add(logger.name)
                    self._loggers.append(logger)

        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        for logger in self._loggers:
            logger.removeHandler(self._handler)
        self._handler = None
        self._loggers = []
        logging.setLogRecordFactory(self.old_factory)

    def get_logs(self):
        return self.records

    def get_logs_as_strings(self):
        return [
            f"{r.levelname} | {r.asctime} | {r.name} | {r.getMessage()}"
            for r in self.records
        ]
