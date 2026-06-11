"""CustomTkinter GUI shell for dat-curator."""

import customtkinter as ctk

from . import __version__
from .paths import CONFIG_FILE
from .status import get_all_source_statuses
from .utils import set_source_enabled


WINDOW_TITLE = f"dat-curator v{__version__}"


class DatCuratorGUI:
    """Minimal CustomTkinter GUI shell."""

    def __init__(self, root, logger):
        self.root = root
        self.logger = logger
        self.status_rows = {}
        self.selected_source_name = None
        self.selected_source_label = None

        self.root.title(WINDOW_TITLE)
        self.root.geometry("1050x500")
        self.root.minsize(850, 400)

        ctk.set_appearance_mode("System")
        ctk.set_default_color_theme("blue")

        self.create_widgets()
        self.set_status("Loading source statuses...")
        self.refresh_statuses()

    def create_widgets(self):
        """Create GUI widgets."""
        self.root.grid_columnconfigure(0, weight=1)
        self.root.grid_rowconfigure(1, weight=1)

        button_frame = ctk.CTkFrame(self.root)
        button_frame.grid(row=0, column=0, sticky="ew", padx=10, pady=10)
        button_frame.grid_columnconfigure(3, weight=1)

        refresh_button = ctk.CTkButton(
            button_frame,
            text="Refresh",
            width=110,
            command=self.refresh_statuses,
        )
        refresh_button.grid(row=0, column=0, padx=(0, 10), pady=5)

        enable_button = ctk.CTkButton(
            button_frame,
            text="Enable selected",
            width=140,
            command=lambda: self.set_selected_source_enabled(True),
        )
        enable_button.grid(row=0, column=1, padx=(0, 10), pady=5)

        disable_button = ctk.CTkButton(
            button_frame,
            text="Disable selected",
            width=150,
            command=lambda: self.set_selected_source_enabled(False),
        )
        disable_button.grid(row=0, column=2, padx=(0, 10), pady=5)

        list_frame = ctk.CTkFrame(self.root)
        list_frame.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        list_frame.grid_columnconfigure(0, weight=3)
        list_frame.grid_columnconfigure(1, weight=1)
        list_frame.grid_columnconfigure(2, weight=2)
        list_frame.grid_columnconfigure(3, weight=6)
        list_frame.grid_rowconfigure(1, weight=1)

        self.create_header_label(list_frame, "Source", 0)
        self.create_header_label(list_frame, "Enabled", 1)
        self.create_header_label(list_frame, "Status", 2)
        self.create_header_label(list_frame, "Next action", 3)

        self.source_list = ctk.CTkScrollableFrame(list_frame)
        self.source_list.grid(
            row=1,
            column=0,
            columnspan=4,
            sticky="nsew",
            padx=5,
            pady=(0, 5),
        )

        self.source_list.grid_columnconfigure(0, weight=3)
        self.source_list.grid_columnconfigure(1, weight=1)
        self.source_list.grid_columnconfigure(2, weight=2)
        self.source_list.grid_columnconfigure(3, weight=6)

        self.status_var = ctk.StringVar(value="Ready")

        status_bar = ctk.CTkLabel(
            self.root,
            textvariable=self.status_var,
            anchor="w",
        )
        status_bar.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 5))

    def create_header_label(self, parent, text, column):
        """Create a header label."""
        label = ctk.CTkLabel(
            parent,
            text=text,
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        label.grid(row=0, column=column, sticky="ew", padx=8, pady=(8, 4))

    def clear_source_rows(self):
        """Remove all source rows from the scrollable list."""
        for widget in self.source_list.winfo_children():
            widget.destroy()

        self.status_rows = {}
        self.selected_source_name = None
        self.selected_source_label = None

    def refresh_statuses(self):
        """Refresh displayed source statuses."""
        self.logger.log("Refreshing source statuses from GUI.")
        self.set_status("Refreshing source statuses...")

        self.clear_source_rows()
        statuses = get_all_source_statuses()

        for row_number, status in enumerate(statuses):
            self.add_source_row(row_number, status)

        self.set_status(f"Loaded {len(statuses)} source statuses.")

    def set_status(self, message):
        """Update the GUI status bar message."""
        self.status_var.set(message)

    def add_source_row(self, row_number, status):
        """Add one source status row."""
        enabled = "Yes" if status.enabled else "No"

        row_frame = ctk.CTkFrame(self.source_list, fg_color="transparent")
        row_frame.grid(row=row_number, column=0, columnspan=4, sticky="ew", pady=1)
        row_frame.grid_columnconfigure(0, weight=3)
        row_frame.grid_columnconfigure(1, weight=1)
        row_frame.grid_columnconfigure(2, weight=2)
        row_frame.grid_columnconfigure(3, weight=6)

        source_label = self.create_row_label(row_frame, status.label, 0)
        enabled_label = self.create_row_label(row_frame, enabled, 1)
        status_label = self.create_row_label(row_frame, status.status, 2)
        action_label = self.create_row_label(row_frame, status.next_action, 3)

        widgets = [
            row_frame,
            source_label,
            enabled_label,
            status_label,
            action_label,
        ]

        for widget in widgets:
            widget.bind(
                "<Button-1>",
                lambda _event, source_status=status: self.select_source(source_status),
            )

        self.status_rows[status.name] = {
            "status": status,
            "widgets": widgets,
        }

    def create_row_label(self, parent, text, column):
        """Create a label used inside a source row."""
        label = ctk.CTkLabel(
            parent,
            text=text,
            anchor="w",
            justify="left",
        )
        label.grid(row=0, column=column, sticky="ew", padx=8, pady=4)
        return label

    def select_source(self, status):
        """Select a source row."""
        self.selected_source_name = status.name
        self.selected_source_label = status.label

        for source_name, row_data in self.status_rows.items():
            row_frame = row_data["widgets"][0]

            if source_name == status.name:
                row_frame.configure(fg_color=("gray85", "gray25"))
            else:
                row_frame.configure(fg_color="transparent")

        self.set_status(f"Selected {status.label} - {status.status}.")

    def set_selected_source_enabled(self, enabled):
        """Enable or disable the selected source."""
        if not self.selected_source_name:
            self.set_status("No source selected.")
            return

        set_source_enabled(CONFIG_FILE, self.selected_source_name, enabled)

        state = "enabled" if enabled else "disabled"
        self.logger.log(f"GUI {state} source: {self.selected_source_label}")
        self.set_status(f"{self.selected_source_label} {state}.")
        self.refresh_statuses()


def run_gui(logger):
    """Launch the dat-curator GUI."""
    logger.log("Launching dat-curator GUI.")

    root = ctk.CTk()
    root.attributes("-topmost", True)
    root.lift()
    root.focus_force()
    root.after(500, lambda: root.attributes("-topmost", False))

    DatCuratorGUI(root, logger)

    root.mainloop()
    logger.log("Closing dat-curator GUI.")
