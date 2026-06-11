"""CustomTkinter GUI shell for dat-curator."""

import customtkinter as ctk

from . import __version__
from .paths import CONFIG_FILE, SOURCES_DIR
from .status import get_all_source_statuses
from .utils import set_source_enabled
from .yaml_utils import load_yaml


WINDOW_TITLE = f"dat-curator v{__version__}"


class DatCuratorGUI:
    """CustomTkinter GUI shell."""

    def __init__(self, root, logger):
        self.root = root
        self.logger = logger
        self.source_statuses = []
        self.selected_source_name = None
        self.selected_source_label = None
        self.left_buttons = {}

        self.root.title(WINDOW_TITLE)
        self.root.geometry("1100x600")
        self.root.minsize(900, 500)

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
            width=120,
            command=self.refresh_statuses,
        )
        refresh_button.grid(row=0, column=0, padx=(0, 10), pady=5)

        self.enable_button = ctk.CTkButton(
            button_frame,
            text="Enable selected",
            width=150,
            command=lambda: self.set_selected_source_enabled(True),
        )
        self.enable_button.grid(row=0, column=1, padx=(0, 10), pady=5)

        self.disable_button = ctk.CTkButton(
            button_frame,
            text="Disable selected",
            width=160,
            command=lambda: self.set_selected_source_enabled(False),
        )
        self.disable_button.grid(row=0, column=2, padx=(0, 10), pady=5)

        main_frame = ctk.CTkFrame(self.root)
        main_frame.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        main_frame.grid_columnconfigure(0, weight=1)
        main_frame.grid_columnconfigure(1, weight=4)
        main_frame.grid_rowconfigure(0, weight=1)

        self.left_panel = ctk.CTkFrame(main_frame)
        self.left_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 10), pady=0)
        self.left_panel.grid_columnconfigure(0, weight=1)
        self.left_panel.grid_rowconfigure(1, weight=1)

        left_title = ctk.CTkLabel(
            self.left_panel,
            text="Navigation",
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        left_title.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 5))

        self.source_list = ctk.CTkScrollableFrame(self.left_panel)
        self.source_list.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 8))
        self.source_list.grid_columnconfigure(0, weight=1)

        self.right_panel = ctk.CTkFrame(main_frame)
        self.right_panel.grid(row=0, column=1, sticky="nsew", pady=0)
        self.right_panel.grid_columnconfigure(0, weight=1)
        self.right_panel.grid_rowconfigure(1, weight=1)

        self.status_var = ctk.StringVar(value="Ready")

        status_bar = ctk.CTkLabel(
            self.root,
            textvariable=self.status_var,
            anchor="w",
        )
        status_bar.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 5))

    def set_status(self, message):
        """Update the GUI status bar message."""
        self.status_var.set(message)

    def clear_right_panel(self):
        """Remove all widgets from the right panel."""
        for widget in self.right_panel.winfo_children():
            widget.destroy()

    def clear_source_list(self):
        """Remove all widgets from the left source list."""
        for widget in self.source_list.winfo_children():
            widget.destroy()

        self.left_buttons = {}

    def refresh_statuses(self):
        """Refresh displayed source statuses."""
        self.logger.log("Refreshing source statuses from GUI.")
        self.set_status("Refreshing source statuses...")

        self.source_statuses = get_all_source_statuses()
        self.selected_source_name = None
        self.selected_source_label = None

        self.populate_left_panel()
        self.show_settings()

        self.set_status(f"Loaded {len(self.source_statuses)} source statuses.")

    def populate_left_panel(self):
        """Populate the left navigation panel."""
        self.clear_source_list()

        settings_button = self.create_nav_button(
            text="Settings",
            command=self.show_settings,
        )
        settings_button.grid(row=0, column=0, sticky="ew", padx=4, pady=(4, 4))
        self.left_buttons["settings"] = settings_button

        spacer = ctk.CTkLabel(self.source_list, text="", height=12)
        spacer.grid(row=1, column=0, sticky="ew")

        for row_number, status in enumerate(self.source_statuses, start=2):
            source_button = self.create_nav_button(
                text=status.label,
                command=lambda source_status=status: self.show_source(source_status),
            )
            source_button.grid(
                row=row_number,
                column=0,
                sticky="ew",
                padx=4,
                pady=(0, 4),
            )
            self.left_buttons[status.name] = source_button

    def create_nav_button(self, text, command):
        """Create a navigation button."""
        return ctk.CTkButton(
            self.source_list,
            text=text,
            anchor="w",
            fg_color="transparent",
            text_color=("black", "white"),
            hover_color=("gray80", "gray25"),
            command=command,
            height=36,
        )

    def select_left_button(self, selected_key):
        """Highlight the selected left-panel button."""
        for key, button in self.left_buttons.items():
            if key == selected_key:
                button.configure(fg_color=("gray75", "gray30"))
            else:
                button.configure(fg_color="transparent")

    def show_settings(self):
        """Show global configuration settings."""
        self.selected_source_name = None
        self.selected_source_label = None
        self.select_left_button("settings")
        self.set_source_buttons_enabled(False)

        self.clear_right_panel()

        title = ctk.CTkLabel(
            self.right_panel,
            text="Settings",
            font=ctk.CTkFont(size=20, weight="bold"),
            anchor="w",
        )
        title.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 8))

        content = ctk.CTkFrame(self.right_panel)
        content.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
        content.grid_columnconfigure(1, weight=1)

        config = load_yaml(CONFIG_FILE)

        settings_rows = [
            (
                "DATRoot parent folder",
                self.get_first_config_value(
                    config,
                    [
                        ("datroot_parent",),
                        ("folders", "datroot_parent"),
                        ("paths", "datroot_parent"),
                        ("settings", "datroot_parent"),
                    ],
                ),
            ),
            (
                "ToSort folder",
                self.get_first_config_value(
                    config,
                    [
                        ("tosort",),
                        ("folders", "tosort"),
                        ("paths", "tosort"),
                        ("settings", "tosort"),
                    ],
                ),
            ),
            (
                "Keep versions",
                self.get_first_config_value(
                    config,
                    [
                        ("keep_versions",),
                        ("settings", "keep_versions"),
                    ],
                ),
            ),
            (
                "Allow DATRoot cleanup",
                self.get_first_config_value(
                    config,
                    [
                        ("allow_datroot_cleanup",),
                        ("settings", "allow_datroot_cleanup"),
                    ],
                ),
            ),
        ]

        intro = ctk.CTkLabel(
            content,
            text="Global configuration values from config.yaml.",
            anchor="w",
            justify="left",
        )
        intro.grid(row=0, column=0, columnspan=2, sticky="ew", padx=12, pady=(12, 14))

        for row_number, (label_text, value) in enumerate(settings_rows, start=1):
            self.create_key_value_row(
                content,
                row_number,
                label_text,
                self.format_config_value(value),
            )

        note = ctk.CTkLabel(
            content,
            text="Editing these settings will be added later.",
            anchor="w",
            justify="left",
        )
        note.grid(
            row=len(settings_rows) + 1,
            column=0,
            columnspan=2,
            sticky="ew",
            padx=12,
            pady=(16, 12),
        )

        self.set_status("Selected Settings.")

    def show_source(self, status):
        """Show selected source details."""
        self.selected_source_name = status.name
        self.selected_source_label = status.label
        self.select_left_button(status.name)
        self.set_source_buttons_enabled(True)

        self.clear_right_panel()

        title = ctk.CTkLabel(
            self.right_panel,
            text=f"Source: {status.label}",
            font=ctk.CTkFont(size=20, weight="bold"),
            anchor="w",
        )
        title.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 8))

        content = ctk.CTkScrollableFrame(self.right_panel)
        content.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
        content.grid_columnconfigure(1, weight=1)

        enabled = "Yes" if status.enabled else "No"

        self.create_key_value_row(content, 0, "Enabled", enabled)
        self.create_key_value_row(content, 1, "Status", status.status)
        self.create_key_value_row(content, 2, "Next action", status.next_action)

        row_number = 3

        config_guidance = self.load_config_source_guidance(status.name)

        if config_guidance:
            self.create_section(
                content,
                row_number,
                "Overview",
                self.format_metadata_value(config_guidance),
            )
            row_number += 1

        source_metadata = self.load_source_metadata(status.name)

        if source_metadata:
            row_number = self.create_metadata_sections(
                content,
                row_number,
                source_metadata,
            )
        else:
            self.create_section(
                content,
                row_number,
                "Guidance",
                "No additional guidance is currently available for this source.",
            )

        self.set_status(f"Selected {status.label} - {status.status}.")

    def create_key_value_row(self, parent, row_number, label_text, value_text):
        """Create a two-column label/value row."""
        label = ctk.CTkLabel(
            parent,
            text=f"{label_text}:",
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        label.grid(row=row_number, column=0, sticky="nw", padx=12, pady=6)

        value = ctk.CTkLabel(
            parent,
            text=value_text,
            anchor="w",
            justify="left",
            wraplength=650,
        )
        value.grid(row=row_number, column=1, sticky="ew", padx=12, pady=6)

    def load_config_source_guidance(self, source_name):
        """Load source overview guidance from config.yaml."""
        config = load_yaml(CONFIG_FILE)

        candidate_paths = [
            ("sources", source_name, "guidance_notes"),
            ("sources", source_name, "notes"),
            ("sources", source_name, "metadata", "guidance_notes"),
        ]

        return self.get_first_config_value(config, candidate_paths)

    def load_source_metadata(self, source_name):
        """Load metadata from a source YAML file."""
        source_yaml = SOURCES_DIR / f"{source_name}.yaml"

        if not source_yaml.exists():
            return {}

        config = load_yaml(source_yaml)

        return self.collect_metadata(config)

    def collect_metadata(self, value):
        """Collect metadata fields from nested YAML data."""
        metadata = {
            "guidance_notes": [],
            "warning": [],
            "notes": [],
        }

        self.collect_metadata_recursive(value, metadata)

        return metadata

    def collect_metadata_recursive(self, value, metadata):
        """Recursively collect metadata fields from YAML data."""
        if isinstance(value, dict):
            for key, item in value.items():
                if key in metadata:
                    metadata[key].append(item)
                else:
                    self.collect_metadata_recursive(item, metadata)

        elif isinstance(value, list):
            for item in value:
                self.collect_metadata_recursive(item, metadata)

    def create_metadata_sections(self, parent, start_row, metadata):
        """Create source metadata sections."""
        row_number = start_row

        sections = [
            ("Guidance", metadata.get("guidance_notes")),
            ("Warning", metadata.get("warning")),
            ("Notes", metadata.get("notes")),
        ]

        section_added = False

        for title, value in sections:
            if not value:
                continue

            self.create_section(
                parent,
                row_number,
                title,
                self.format_metadata_value(value),
            )
            row_number += 1
            section_added = True

        if not section_added:
            self.create_section(
                parent,
                row_number,
                "Guidance",
                "No additional guidance is currently available for this source.",
            )
            row_number += 1

        return row_number

    def create_section(self, parent, row_number, title, text):
        """Create a titled text section."""
        section = ctk.CTkFrame(parent)
        section.grid(
            row=row_number,
            column=0,
            columnspan=2,
            sticky="ew",
            padx=12,
            pady=(12, 4),
        )
        section.grid_columnconfigure(0, weight=1)

        title_label = ctk.CTkLabel(
            section,
            text=title,
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        title_label.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 4))

        body_label = ctk.CTkLabel(
            section,
            text=text,
            anchor="w",
            justify="left",
            wraplength=700,
        )
        body_label.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 10))

    def format_metadata_value(self, value):
        """Format metadata values for display."""
        if isinstance(value, list):
            lines = []

            for item in value:
                formatted = self.format_metadata_value(item)

                if "\n" in formatted:
                    lines.append(formatted)
                else:
                    lines.append(f"- {formatted}")

            return "\n".join(lines)

        if isinstance(value, dict):
            lines = []

            for key, item in value.items():
                formatted = self.format_metadata_value(item)
                lines.append(f"{key}: {formatted}")

            return "\n".join(lines)

        return str(value)

    def set_source_buttons_enabled(self, enabled):
        """Enable or disable source-specific action buttons."""
        state = "normal" if enabled else "disabled"
        self.enable_button.configure(state=state)
        self.disable_button.configure(state=state)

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

    def get_first_config_value(self, config, paths):
        """Return the first matching value from config using candidate paths."""
        for path in paths:
            value = config

            for key in path:
                if not isinstance(value, dict) or key not in value:
                    value = None
                    break

                value = value[key]

            if value is not None:
                return value

        return None

    def format_config_value(self, value):
        """Format config values for display."""
        if value is None:
            return "Not set"

        if isinstance(value, bool):
            return "Yes" if value else "No"

        return str(value)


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
