from pathlib import Path
from datetime import datetime


class Logger:
    def __init__(self, logs_dir):
        logs_dir.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        self.log_file = logs_dir / f"dat-curator_{timestamp}.log"

    def log(self, message):
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"{timestamp} - {message}"

        print(line, flush=True)

        with self.log_file.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
