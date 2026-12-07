from datetime import datetime
from time import monotonic


class FileProgress:
    """Throttled, advisory file counts for synchronous disk-heavy work.

    Small fast phases remain quiet. Large phases announce their start;
    slow phases report completed work at most once every two seconds.
    Reporting must not affect transaction correctness.
    """
    def __init__(self, emit, label, total=None):
        self.emit = emit
        self.label = label
        self.total = total
        self.current = 0
        self.last_report = monotonic()
        if total is not None and total >= 50:
            self._report()

    def _report(self):
        if self.emit is None:
            return
        count = f"{self.current:,}"
        if self.total is not None:
            count += f"/{self.total:,}"
        try:
            self.emit(f"{self.label}: {count} files processed.")
        except Exception:
            # Observability must not turn a successful write into a failure.
            pass

    def advance(self):
        self.current += 1
        if self.emit is None:
            return
        now = monotonic()
        if now - self.last_report >= 2:
            self._report()
            self.last_report = now


class ByteProgress:
    """Report real streamed byte counts for slow individual large files.

    No extra timing or log output for ordinary small DATs. The count
    describes bytes processed, not successful final integrity validation.
    """
    def __init__(self, emit, label, total, *, announce=False):
        self.emit = emit if total >= 16 * 1024 * 1024 else None
        self.label = label
        self.total = total
        self.current = 0
        if self.emit is not None:
            self.last_report = monotonic()
            if announce:
                self._report()

    def _report(self):
        mib = 1024 * 1024
        try:
            self.emit(f"{self.label}: {self.current / mib:,.1f}/"
                      f"{self.total / mib:,.1f} MiB processed.")
        except Exception:
            pass

    def advance(self, size):
        if self.emit is None:
            return
        self.current += size
        now = monotonic()
        if now - self.last_report >= 2:
            self._report()
            self.last_report = now


class Logger:
    def __init__(self, logs_dir):
        logs_dir.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        self.log_file = logs_dir / f"dat-curator_{timestamp}.log"
        self.listeners = []
        self.progress_listeners = []

    def add_listener(self, listener):
        """Register a callback to receive GUI progress messages."""
        if listener not in self.listeners:
            self.listeners.append(listener)

    def remove_listener(self, listener):
        """Remove a previously registered listener."""
        if listener in self.listeners:
            self.listeners.remove(listener)

    def add_progress_listener(self, listener):
        """Register a callback for structured progress events."""
        if listener not in self.progress_listeners:
            self.progress_listeners.append(listener)

    def remove_progress_listener(self, listener):
        """Remove a structured progress callback."""
        if listener in self.progress_listeners:
            self.progress_listeners.remove(listener)

    def write_line(self, message):
        """Write a timestamped line to console and disk log."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"{timestamp} - {message}"

        print(line, flush=True)

        with self.log_file.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def log(self, message):
        """Write a detailed log message to console and disk only."""
        self.write_line(message)

    def progress(self, message):
        """Write a user-facing progress message to console, disk and GUI listeners."""
        self.write_line(message)

        for listener in list(self.listeners):
            listener(message)

    def report_progress(
        self,
        source,
        phase,
        message,
        current=None,
        total=None,
        item=None,
    ):
        """Report a structured source progress event."""
        if (current is None) != (total is None):
            raise ValueError(
                "Progress current and total must be provided together."
            )

        if current is not None:
            if not (
                0 <= current <= total
                and total > 0
            ):
                raise ValueError(
                    "Progress requires 0 <= current <= total, with total > 0."
                )

        event = {
            "source": source,
            "phase": phase,
            "message": message,
            "current": current,
            "total": total,
            "item": item,
        }

        # Preserve ordinary CLI, file and GUI activity messages.
        self.progress(f"{source}: {message}")

        # Structured listeners can update progress indicators
        # without interpreting the text of the log message.
        for listener in list(self.progress_listeners):
            listener(event)
