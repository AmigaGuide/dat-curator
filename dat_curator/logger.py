from datetime import datetime


class Logger:
    def __init__(self, logs_dir):
        logs_dir.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        self.log_file = logs_dir / f"dat-curator_{timestamp}.log"
        self.listeners = []

    def add_listener(self, listener):
        """Register a callback to receive GUI progress messages."""
        if listener not in self.listeners:
            self.listeners.append(listener)

    def remove_listener(self, listener):
        """Remove a previously registered listener."""
        if listener in self.listeners:
            self.listeners.remove(listener)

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
