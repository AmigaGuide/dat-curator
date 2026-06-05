"""Minimal Tkinter GUI shell for dat-curator."""

import tkinter as tk
from tkinter import ttk

from . import __version__
from .status import get_all_source_statuses


WINDOW_TITLE = f"dat-curator v{__version__}"


class DatCuratorGUI:
    """Minimal read-only GUI shell."""

    def __init__(self, root, logger):
        self.root = root
        self.logger = logger
        self.root.title(WINDOW_TITLE)
        self.root.geometry("900x400")

        self.create_widgets()
        self.set_status("Loading source statuses...")
        self.refresh_statuses()

    def create_widgets(self):
        """Create GUI widgets."""
        top_frame = ttk.Frame(self.root)
        top_frame.pack(fill="x", padx=10, pady=10)

        refresh_button = ttk.Button(
            top_frame,
            text="Refresh",
            command=self.refresh_statuses,
        )
        refresh_button.pack(side="left")

        self.tree = ttk.Treeview(
            self.root,
            columns=("source", "enabled", "status", "next_action"),
            show="headings",
        )

        self.tree.heading("source", text="Source")
        self.tree.heading("enabled", text="Enabled")
        self.tree.heading("status", text="Status")
        self.tree.heading("next_action", text="Next action")

        self.tree.column("source", width=180)
        self.tree.column("enabled", width=80, anchor="center")
        self.tree.column("status", width=180)
        self.tree.column("next_action", width=500)

        self.tree.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        
        self.status_var = tk.StringVar(value="Ready")

        status_bar = ttk.Label(
            self.root,
            textvariable=self.status_var,
            relief="sunken",
            anchor="w",
            padding=(5, 2),
        )
        status_bar.pack(fill="x", side="bottom")        

    def set_status(self, message):
        """Update the GUI status bar message."""
        self.status_var.set(message)

    def refresh_statuses(self):
        """Refresh displayed source statuses."""
        self.logger.log("Refreshing source statuses from GUI.")
        self.set_status("Refreshing source statuses...")

        for item in self.tree.get_children():
            self.tree.delete(item)

        statuses = get_all_source_statuses()

        for status in statuses:
            enabled = "Yes" if status.enabled else "No"

            self.tree.insert(
                "",
                "end",
                values=(
                    status.label,
                    enabled,
                    status.status,
                    status.next_action,
                ),
            )

        self.set_status(f"Loaded {len(statuses)} source statuses.")


def run_gui(logger):
    """Launch the dat-curator GUI."""

    logger.log("Launching dat-curator GUI.")
    root = tk.Tk()
    root.attributes("-topmost", True)
    root.lift()
    root.focus_force()
    root.after(500, lambda: root.attributes("-topmost", False))
    DatCuratorGUI(root, logger)
    root.mainloop()
    logger.log("Closing dat-curator GUI.")
