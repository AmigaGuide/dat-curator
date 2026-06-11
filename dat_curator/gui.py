"""CustomTkinter GUI shell for dat-curator."""

import customtkinter as ctk
import tkinter as tk
import textwrap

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

        content_outer, content = self.create_scrollable_content_panel(self.right_panel)
        content_outer.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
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

        content_outer, content = self.create_scrollable_content_panel(self.right_panel)
        content_outer.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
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
            row_number += 2

        source_sections = self.load_source_sections(status.name)

        if source_sections:
            row_number = self.create_source_yaml_sections(
                content,
                row_number,
                source_sections,
            )
        else:
            self.create_section(
                content,
                row_number,
                "Guidance",
                "No additional guidance is currently available for this source.",
            )

        self.set_status(f"Selected {status.label} - {status.status}.")
        content.update_idletasks()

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
            width=1,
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
            text = self.format_metadata_value(value).strip()

            if not text:
                continue

            self.create_section(
                parent,
                row_number,
                title,
                text,
            )
            row_number += 2
            section_added = True

        if not section_added:
            self.create_section(
                parent,
                row_number,
                "Guidance",
                "No additional guidance is currently available for this source.",
            )
            row_number += 2

        return row_number

    def create_section(self, parent, row_number, title, text):
        """Create a titled read-only text section."""
        title_label = ctk.CTkLabel(
            parent,
            text=title,
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        title_label.grid(
            row=row_number,
            column=0,
            columnspan=2,
            sticky="ew",
            padx=12,
            pady=(18, 4),
        )

        body_text = tk.Text(
            parent,
            wrap="word",
            height=1,
            background="#2b2b2b",
            foreground="white",
            borderwidth=0,
            highlightthickness=0,
            font=("Segoe UI", 11),
            padx=0,
            pady=0,
        )
        body_text.grid(
            row=row_number + 1,
            column=0,
            columnspan=2,
            sticky="ew",
            padx=12,
            pady=(0, 8),
        )

        body_text.insert("1.0", text)
        body_text.configure(state="disabled")

        def update_text_height(_event=None):
            available_width = max(300, parent.winfo_width() - 140)
            average_character_width = 8
            max_chars_per_line = max(40, available_width // average_character_width)

            estimated_lines = 0

            for line in text.splitlines():
                if not line.strip():
                    estimated_lines += 1
                    continue

                estimated_lines += max(1, (len(line) // max_chars_per_line) + 1)

            estimated_lines = max(2, estimated_lines)

            body_text.configure(state="normal")
            body_text.configure(height=estimated_lines)
            body_text.configure(state="disabled")

            scroll_canvas = getattr(parent, "_scroll_canvas", None)

            if scroll_canvas is not None:
                scroll_canvas.configure(scrollregion=scroll_canvas.bbox("all"))

        body_text.bind("<Configure>", update_text_height)
        parent.bind("<Configure>", update_text_height, add="+")
        self.root.after(100, update_text_height)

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

    def load_source_sections(self, source_name):
        """Load section-aware metadata from a source YAML file."""
        source_yaml = SOURCES_DIR / f"{source_name}.yaml"

        if not source_yaml.exists():
            return []

        config = load_yaml(source_yaml)
        sections = []

        for section_name, section_data in config.items():
            if not isinstance(section_data, dict):
                continue

            section_text = self.format_source_yaml_section(section_name, section_data)

            if section_text.strip():
                sections.append(
                    {
                        "title": self.format_section_title(section_name),
                        "text": section_text.strip(),
                    }
                )

        return sections

    def create_source_yaml_sections(self, parent, start_row, sections):
        """Create section-aware source YAML panels."""
        row_number = start_row

        for section in sections:
            self.create_section(
                parent,
                row_number,
                section["title"],
                section["text"],
            )
            row_number += 2

        parent.update_idletasks()
        return row_number

    def format_section_title(self, section_name):
        """Format a YAML section name for display."""
        title_map = {
            "source": "Source details",
            "setup": "Setup",
            "settings": "Settings",
            "destinations": "Destinations",
            "download": "Download",
            "skip": "Skip",
            "unavailable": "Unavailable",
        }

        return title_map.get(section_name, section_name.replace("_", " ").title())

    def format_source_yaml_section(self, section_name, section_data):
        """Format a single top-level source YAML section."""
        lines = []

        guidance = section_data.get("guidance_notes")
        warning = section_data.get("warning")
        notes = section_data.get("notes")
        supported_content = section_data.get("supported_content")
        ignored_content = section_data.get("ignored_content")

        if guidance:
            lines.append(self.format_metadata_value(guidance).strip())

        if supported_content:
            lines.append("")
            lines.append("Supported content:")
            lines.append(self.format_metadata_value(supported_content).strip())

        if ignored_content:
            lines.append("")
            lines.append("Ignored content:")
            lines.append(self.format_metadata_value(ignored_content).strip())

        if warning:
            lines.append("")
            lines.append("Warning:")
            lines.append(self.format_metadata_value(warning).strip())

        if notes:
            lines.append("")
            lines.append("Notes:")
            lines.append(self.format_metadata_value(notes).strip())

        summary = self.summarise_source_yaml_section(section_name, section_data)

        if summary:
            lines.append("")
            lines.extend(summary)

        return "\n".join(lines).strip()

    def summarise_source_yaml_section(self, section_name, section_data):
        """Summarise non-metadata content in a YAML section."""
        ignored_keys = {
            "guidance_notes",
            "warning",
            "notes",
            "metadata",
            "supported_content",
            "ignored_content",
        }

        content = {
            key: value
            for key, value in section_data.items()
            if key not in ignored_keys
        }

        if not content:
            return []

        if section_name in {"download", "skip", "unavailable", "destinations"}:
            entry_count = self.count_yaml_entries(content)
            group_count = self.count_yaml_groups(content)

            lines = [
                f"Groups: {group_count}",
                f"Entries: {entry_count}",
            ]

            group_names = self.get_yaml_group_names(content)

            if group_names:
                lines.append("")
                lines.append("Groups listed:")
                lines.extend(f"- {name}" for name in group_names[:12])

                if len(group_names) > 12:
                    lines.append(f"- ...and {len(group_names) - 12} more")

            return lines

        lines = []

        for key, value in content.items():
            if isinstance(value, (dict, list)):
                continue

            lines.append(f"{key.replace('_', ' ').title()}: {value}")

        return lines

    def count_yaml_entries(self, value):
        """Count leaf entries in nested YAML data."""
        if isinstance(value, dict):
            return sum(self.count_yaml_entries(item) for item in value.values())

        if isinstance(value, list):
            return len(value)

        if value is None:
            return 0

        return 1

    def count_yaml_groups(self, value):
        """Count top-level groups in nested YAML data."""
        if not isinstance(value, dict):
            return 0

        return len(value)

    def get_yaml_group_names(self, value):
        """Return top-level group names from YAML mapping data."""
        if not isinstance(value, dict):
            return []

        return [str(key) for key in value.keys()]

    def create_scrollable_content_panel(self, parent):
        """Create a reliable scrollable content area."""
        outer_frame = ctk.CTkFrame(parent)
        outer_frame.grid_columnconfigure(0, weight=1)
        outer_frame.grid_rowconfigure(0, weight=1)

        canvas = tk.Canvas(
            outer_frame,
            highlightthickness=0,
            borderwidth=0,
            background="#2b2b2b",
        )
        canvas.grid(row=0, column=0, sticky="nsew")

        scrollbar = ctk.CTkScrollbar(
            outer_frame,
            orientation="vertical",
            command=canvas.yview,
        )
        scrollbar.grid(row=0, column=1, sticky="ns")

        canvas.configure(yscrollcommand=scrollbar.set)

        content_frame = ctk.CTkFrame(canvas, fg_color="transparent")
        content_frame._scroll_canvas = canvas
        content_window = canvas.create_window(
            (0, 0),
            window=content_frame,
            anchor="nw",
        )

        def update_scroll_region(_event):
            canvas.configure(scrollregion=canvas.bbox("all"))

        def update_content_width(event):
            canvas.itemconfigure(content_window, width=event.width)

        def on_mousewheel(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

        content_frame.bind("<Configure>", update_scroll_region)
        canvas.bind("<Configure>", update_content_width)
        canvas.bind("<Enter>", lambda _event: canvas.bind_all("<MouseWheel>", on_mousewheel))
        canvas.bind("<Leave>", lambda _event: canvas.unbind_all("<MouseWheel>"))

        return outer_frame, content_frame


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
