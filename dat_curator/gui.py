"""Minimal Tkinter GUI shell for dat-curator."""

import tkinter as tk
from tkinter import ttk

from . import __version__
from .status import get_all_source_statuses
from .paths import CONFIG_FILE
from .utils import set_source_enabled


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

        enable_button = ttk.Button(
            top_frame,
            text="Enable selected",
            command=lambda: self.set_selected_source_enabled(True),
        )
        enable_button.pack(side="left", padx=(10, 0))

        disable_button = ttk.Button(
            top_frame,
            text="Disable selected",
            command=lambda: self.set_selected_source_enabled(False),
        )
        disable_button.pack(side="left", padx=(5, 0))

        tree_frame = ttk.Frame(self.root)
        tree_frame.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        self.tree = ttk.Treeview(
            tree_frame,
            columns=("source", "enabled", "status", "next_action"),
            show="headings",
            selectmode="browse",
        )

        self.tree.heading("source", text="Source", anchor="w")
        self.tree.heading("enabled", text="Enabled", anchor="center")
        self.tree.heading("status", text="Status", anchor="w")
        self.tree.heading("next_action", text="Next action", anchor="w")

        self.tree.column("source", width=180, anchor="w")
        self.tree.column("enabled", width=80, anchor="center")
        self.tree.column("status", width=180, anchor="w")
        self.tree.column("next_action", width=500, anchor="w")

        scrollbar = ttk.Scrollbar(
            tree_frame,
            orient="vertical",
            command=self.tree.yview,
        )

        self.tree.configure(yscrollcommand=scrollbar.set)

        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.tree.bind("<<TreeviewSelect>>", self.on_source_selected)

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

    def on_source_selected(self, _event):
        """Update status bar when a source row is selected."""
        selected_items = self.tree.selection()

        if not selected_items:
            self.set_status("No source selected.")
            return

        item_values = self.tree.item(selected_items[0], "values")
        source = item_values[0]
        status = item_values[2]

        self.set_status(f"Selected {source} - {status}.")

    def set_selected_source_enabled(self, enabled):
        """Enable or disable the selected source."""
        selected_items = self.tree.selection()

        if not selected_items:
            self.set_status("No source selected.")
            return

        item_values = self.tree.item(selected_items[0], "values")
        source_label = item_values[0]

        statuses = get_all_source_statuses()

        for status in statuses:
            if status.label == source_label:
                set_source_enabled(CONFIG_FILE, status.name, enabled)

                state = "enabled" if enabled else "disabled"
                self.logger.log(f"GUI {state} source: {status.label}")
                self.set_status(f"{status.label} {state}.")
                self.refresh_statuses()
                return

        self.set_status(f"Unable to find source: {source_label}")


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
