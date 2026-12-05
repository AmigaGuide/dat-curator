"""CustomTkinter GUI shell for dat-curator."""

from copy import deepcopy
import customtkinter as ctk
import tkinter as tk
import os
import subprocess
import sys
import queue
import threading
import webbrowser
from tkinter import filedialog, messagebox
from datetime import datetime
from pathlib import Path

from . import __version__
from .paths import (
    CACHE_DIR,
    CONFIG_FILE,
    GUI_NOTES_FILE,
    PROJECT_ROOT,
    SOURCES_DIR,
    STATE_DIR,
    ensure_folders,
)
from .nointro_archive import NointroArchiveError, ensure_nointro_incoming_folder
from .nointro_session import (
    DATOMATIC_TERMS_URL,
    NointroSession,
)
from .nointro_terms import (
    TermsReviewRequired,
    accept_current_terms,
    fetch_current_terms_fingerprint,
)
from .result import (
    REVIEW_REASON_TERMS_ACCEPTANCE,
    nointro_terms_acceptance_pending,
    resolve_nointro_terms_acceptance,
)
from .nointro_review import (
    complete_nointro_review,
    nointro_download_removals,
)
from .mame_options import STRIP_KEY, read_mame_options, save_mame_option
from .hbmame import (
    read_hbmame_initial_option, read_hbmame_strip_versions_setting,
    save_hbmame_initial_option,
)
from .redump_options import read_redump_options, save_redump_option
from .redump import complete_redump_review
from .status import (
    FAILURE_OUTCOMES, get_all_source_statuses, get_recovery_blockers,
    RECOVERY_REQUIRED,
)
from .deployment_recovery import inspect_recovery_for_gui, run_recovery_action
from .deployment_journal import run_terminal_prune
from .dat_statistics import load_selection_statistics, format_selection_statistics
from .configuration import (
    inspect_configuration, configuration_candidate, save_configuration,
    validate_configuration, SETUP_GUIDANCE,
)
from .utils import (
    set_source_enabled,
    set_nointro_supplemental_checking,
)
from .yaml_utils import load_yaml
from .source_selection_utils import (
    load_source_selection_tree,
    save_source_selection_tree,
    collect_leaf_states,
    initial_selection_review_snapshot,
    complete_initial_selection_review,
)


WINDOW_TITLE = f"dat-curator v{__version__}"
SUPPORTED_SOURCES_TEXT = (
    "It currently supports Redump, No-Intro, MAME, MAME Reference Sets, "
    "HBMAME, NonMAME and TeknoParrot."
)
PROJECT_LINKS = [
    {"label": "dat-curator on GitHub", "url": "https://github.com/AmigaGuide/dat-curator"},
]
WARNING_PREFIX = "\u26A0\uFE0E "
FAILURE_PREFIX = "\u2717 "
GUI_RECOVERY_GUIDANCE = (
    "Select Inspect recovery to review the outstanding transaction and its available actions. "
    "Alternatively, run python -m dat_curator recovery in the project directory."
)


class ToolTip:
    """Display a small explanatory tooltip for a Tkinter widget."""

    def __init__(self, widget, text, delay=500):
        self.widget = widget
        self.text = text
        self.delay = delay

        self.after_id = None
        self.window = None

        widget.bind("<Enter>", self.schedule, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")
        widget.bind("<Destroy>", self.hide, add="+")

    def schedule(self, event=None):
        """Schedule the tooltip after a short hover delay."""
        self.hide()

        if not self.text:
            return

        self.after_id = self.widget.after(
            self.delay,
            self.show,
        )

    def show(self):
        """Display the tooltip near the mouse pointer."""
        self.after_id = None

        if self.window is not None:
            return

        if not self.widget.winfo_exists():
            return

        x = self.widget.winfo_pointerx() + 15
        y = self.widget.winfo_pointery() + 20

        self.window = tk.Toplevel(self.widget)
        self.window.wm_overrideredirect(True)
        self.window.wm_attributes("-topmost", True)

        label = tk.Label(
            self.window,
            text=self.text,
            justify="left",
            background="#ffffe0",
            foreground="#202020",
            relief="solid",
            borderwidth=1,
            padx=8,
            pady=5,
            wraplength=350,
        )
        label.pack()

        self.window.update_idletasks()

        screen_width = self.widget.winfo_screenwidth()
        screen_height = self.widget.winfo_screenheight()

        x = min(
            x,
            max(0, screen_width - self.window.winfo_reqwidth() - 10),
        )
        y = min(
            y,
            max(0, screen_height - self.window.winfo_reqheight() - 10),
        )

        self.window.wm_geometry(f"+{x}+{y}")

    def hide(self, event=None):
        """Cancel a pending tooltip and remove any visible tooltip."""
        if self.after_id is not None:
            self.widget.after_cancel(self.after_id)
            self.after_id = None

        if self.window is not None:
            self.window.destroy()
            self.window = None


class DatCuratorGUI:
    """CustomTkinter GUI shell."""

    def __init__(self, root, logger):
        self.root = root
        self.active_scroll_target = None
        self.logger = logger
        self.source_statuses = []
        self.selected_source_name = None
        self.selected_source_label = None
        self.left_buttons = {}
        self.datroot_value = ""
        self.tosort_value = ""
        self.current_selection_tree = []
        self.selection_statistics = {}
        self.statistics_size_units = "binary"
        self.logger_queue = queue.Queue()
        self.source_result_queue = queue.Queue()
        self.recovery_target = None
        self.nointro_reviewed_fingerprint = None
        self.source_running = False
        self.source_worker = None
        self.running_locked_controls = {}
        self.redump_review_addition_vars = {}
        self.nointro_review_addition_vars = {}
        self.run_source_button = None
        self.source_action_labels = {}
        self.review_complete_button = None
        self.folder_naming_checkbox = None
        self.initial_review_snapshot = None
        self.current_page = "welcome"
        self.configuration_required = False
        self.project_folders_ready = False
        self.settings_state = None
        self.settings_candidate = None
        self.source_selection_dirty = False
        self.dirty_source_name = None
        self.run_all_button = None
        self.run_all_tooltip = None
        self.batch_queue = queue.Queue()
        self.batch_stop_event = threading.Event()
        self.batch_stop_button = None
        self.batch_overall_label = None
        self.batch_overall_bar = None
        self.batch_current_label = None
        self.batch_current_bar = None
        self.batch_current_detail = None
        self.batch_explanation_label = None
        self.batch_result_labels = {}
        self.root.title(WINDOW_TITLE)
        self.root.geometry("1100x600")
        self.root.minsize(900, 500)
        self.root.protocol("WM_DELETE_WINDOW", self.on_window_close)
        ctk.set_appearance_mode("System")
        ctk.set_default_color_theme("blue")
        self.native_appearance_mode = ctk.get_appearance_mode()
        self.create_widgets()
        self.root.after(250, self.refresh_native_appearance)
        self.logger.add_listener(self.append_logger_message)
        self.root.after(100, self.process_logger_queue)
        self.root.after(100, self.process_source_result_queue)
        self.root.after(100, self.process_batch_queue)
        self.set_status("Loading source statuses...")
        self.refresh_statuses()

    def create_widgets(self):
        """Create GUI widgets."""
        self.root.grid_columnconfigure(0, weight=1)
        self.root.grid_rowconfigure(1, weight=1)

        button_frame = ctk.CTkFrame(self.root)
        button_frame.grid(row=0, column=0, sticky="ew", padx=10, pady=10)
        navigation = ctk.CTkFrame(button_frame, fg_color="transparent")
        source_actions = ctk.CTkFrame(button_frame, fg_color="transparent")

        refresh_button = ctk.CTkButton(
            navigation,
            text="Refresh",
            width=120,
            command=self.refresh_statuses,
        )
        refresh_button.grid(row=0, column=0, padx=(0, 10), pady=5)

        settings_button = ctk.CTkButton(
            navigation,
            text="Settings",
            width=120,
            command=self.show_settings,
        )
        settings_button.grid(row=0, column=1, padx=(0, 10), pady=5)

        self.about_button = ctk.CTkButton(
            navigation,
            text="About",
            width=100,
            command=self.show_about,
        )
        self.about_button.grid(row=0, column=2, padx=(0, 10), pady=5)

        self.enable_button = ctk.CTkButton(
            source_actions,
            text="Enable source",
            width=150,
            command=lambda: self.set_current_source_enabled(True),
        )
        self.enable_button.grid(row=0, column=0, padx=(0, 10), pady=5)

        self.disable_button = ctk.CTkButton(
            source_actions,
            text="Disable source",
            width=160,
            command=lambda: self.set_current_source_enabled(False),
        )
        self.disable_button.grid(row=0, column=1, padx=(0, 10), pady=5)

        self.discard_source_changes_button = ctk.CTkButton(
            source_actions,
            text="Discard source changes",
            width=150,
            command=self.discard_source_selection_changes,
        )

        self.discard_source_changes_button.grid(
            row=0,
            column=2,
            padx=(0, 10),
            pady=5,
        )

        self.save_source_changes_button = ctk.CTkButton(
            source_actions,
            text="Save source changes",
            width=170,
            command=self.save_source_selection_changes,
        )
        self.save_source_changes_button.grid(row=0, column=3, padx=(0, 10), pady=5)

        self.configure_toolbar_layout(button_frame, navigation, source_actions)

        # Native Tk splitters manage the existing CTk panes. Sizes are
        # session-only; the toolbar stays outside both splitters.
        self.workspace_splitter = self.create_panel_splitter(self.root, "vertical")
        self.workspace_splitter.grid(
            row=1, column=0, sticky="nsew", padx=10, pady=(0, 10),
        )
        self.source_splitter = self.create_panel_splitter(
            self.workspace_splitter, "horizontal",
        )

        self.left_panel = ctk.CTkFrame(
            self.source_splitter, bg_color=("#d0d0d0", "#444444"),
        )
        self.left_panel.grid_columnconfigure(0, weight=1)
        self.left_panel.grid_rowconfigure(1, weight=1)

        sources_header = ctk.CTkFrame(
            self.left_panel,
            fg_color="transparent",
        )
        sources_header.grid(
            row=0,
            column=0,
            sticky="ew",
            padx=12,
            pady=(10, 5),
        )
        sources_header.grid_columnconfigure(0, weight=1)

        left_title = ctk.CTkLabel(
            sources_header,
            text="Sources",
            font=ctk.CTkFont(size=20, weight="bold"),
            anchor="w",
        )
        left_title.grid(row=0, column=0, sticky="w")

        self.run_all_button = ctk.CTkButton(
            sources_header,
            text="Run all",
            width=85,
            height=32,
            state="disabled",
            command=self.start_batch_run,
        )
        self.run_all_button.grid(
            row=0,
            column=1,
            sticky="e",
            padx=(8, 0),
        )

        self.run_all_tooltip = ToolTip(
            self.run_all_button,
            "Checking batch readiness...",
        )

        source_outer, self.source_list = self.create_scrollable_content_panel(
            self.left_panel, activate=False,
        )
        source_outer.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 8))
        self.source_list.grid_columnconfigure(0, minsize=32)
        self.source_list.grid_columnconfigure(1, weight=1)

        self.right_panel = ctk.CTkFrame(
            self.source_splitter, bg_color=("#d0d0d0", "#444444"),
        )
        self.right_panel.grid_columnconfigure(0, weight=1)
        self.right_panel.grid_rowconfigure(1, weight=1)

        self.activity_log_frame = ctk.CTkFrame(
            self.workspace_splitter, bg_color=("#d0d0d0", "#444444"),
        )

        self.activity_log_frame.grid_columnconfigure(0, weight=1)
        self.activity_log_frame.grid_rowconfigure(1, weight=1)

        activity_log_title = ctk.CTkLabel(
            self.activity_log_frame,
            text="Activity log",
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        activity_log_title.grid(row=0, column=0, sticky="ew", padx=10, pady=(8, 2))

        colours = self.get_theme_colours()

        log_container = ctk.CTkFrame(
            self.activity_log_frame,
            fg_color="transparent",
        )
        log_container.grid(
            row=1,
            column=0,
            sticky="nsew",
            padx=10,
            pady=(0, 6),
        )

        log_container.grid_columnconfigure(0, weight=1)
        log_container.grid_rowconfigure(0, weight=1)

        self.activity_log_text = tk.Text(
            log_container,
            wrap="word",
            height=4,
            background=colours["text_bg"],
            foreground=colours["text_fg"],
            borderwidth=0,
            highlightthickness=0,
            font=("Consolas", 11),
            state="disabled",
        )
        self.activity_log_text._dat_curator_theme_role = "text"
        self.activity_log_text.grid(
            row=0,
            column=0,
            sticky="nsew",
        )

        activity_scrollbar = self.create_scroll_controls(
            log_container, self.activity_log_text,
        )
        activity_scrollbar.grid(row=0, column=1, sticky="ns")
        self.activity_log_frame._scroll_target = self.activity_log_text

        self.configure_panel_sizes()
        self.bind_scroll_navigation()

        self.append_activity_log("GUI started.")

    def configure_toolbar_layout(self, frame, navigation, source_actions):
        """Keep all toolbar actions accessible at narrower window widths."""
        frame.grid_columnconfigure(2, weight=1)
        compact = True
        navigation.grid(row=0, column=0, sticky="w")
        source_actions.grid(row=1, column=0, columnspan=3, sticky="w")

        def reflow(_event=None):
            nonlocal compact
            width = frame.winfo_width()
            if width <= 1:
                return

            # Widget requests already include the active display scaling.
            required_width = navigation.winfo_reqwidth() + source_actions.winfo_reqwidth()
            needs_compact = width < required_width

            if needs_compact != compact:
                compact = needs_compact
                if compact:
                    source_actions.grid(row=1, column=0, columnspan=3, sticky="w")
                else:
                    source_actions.grid(row=0, column=1, columnspan=1, sticky="w")

        frame.bind("<Configure>", reflow, add="+")
        self.root.after_idle(reflow)

    def panel_pixels(self, logical_pixels):
        """Scale native Tk sash and pane sizes for the initial display DPI."""
        scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        return round(logical_pixels * scale)

    def create_panel_splitter(self, parent, orientation):
        """Create a native, draggable divider with a theme-compatible colour."""
        dark = ctk.get_appearance_mode() == "Dark"
        splitter = tk.PanedWindow(
            parent,
            orient=orientation,
            background="#444444" if dark else "#d0d0d0",
            borderwidth=0,
            relief="flat",
            sashwidth=self.panel_pixels(8),
            sashpad=0,
            sashrelief="flat",
            sashcursor=("sb_h_double_arrow" if orientation == "horizontal"
                        else "sb_v_double_arrow"),
            showhandle=False,
            opaqueresize=True,
        )
        splitter._dat_curator_theme_role = "splitter"
        return splitter

    def configure_panel_sizes(self):
        """Set initial proportions and prevent either panel from collapsing."""
        pixels = self.panel_pixels
        # Both source panes grow with the window. The log keeps its chosen
        # height when the window is resized, unless minimum sizes intervene.
        # CTk and Tk can report different display scaling on Windows.
        # Reserve space for the Sources heading, Run all, status icons,
        # the longest current source label and the scrollbar.
        left_minimum = max(
            pixels(260),
            round(self.run_all_button.winfo_reqwidth() * 260 / 85),
        )
        self.source_splitter.add(
            self.left_panel, width=left_minimum, minsize=left_minimum,
            stretch="always",
        )
        self.source_splitter.add(
            self.right_panel, width=pixels(810), minsize=pixels(500),
            stretch="always",
        )
        self.workspace_splitter.add(
            self.source_splitter, height=pixels(350), minsize=pixels(245),
            stretch="always",
        )
        self.workspace_splitter.add(
            self.activity_log_frame, height=pixels(180), minsize=pixels(100),
            stretch="never",
        )

    def set_status(self, message):
        """Display the current status in the native window title bar."""
        self.root.title(f"{WINDOW_TITLE} [{message}]" if message else WINDOW_TITLE)

    def clear_right_panel(self):
        """Remove all widgets from the right panel."""
        old_target = getattr(self.right_panel, "_scroll_target", None)
        self.right_panel._scroll_target = None
        if self.active_scroll_target is old_target:
            self.active_scroll_target = None
        for widget in self.right_panel.winfo_children():
            widget.destroy()
        self.review_complete_button = None
        self.folder_naming_checkbox = None
        self.initial_review_snapshot = None

    def clear_source_list(self):
        """Remove all widgets from the left source list."""
        for widget in self.source_list.winfo_children():
            widget.destroy()

        self.left_buttons = {}

    def enter_settings_only(self, state):
        """Disable source navigation until global configuration is valid."""
        self.configuration_required = True
        self.project_folders_ready = False
        self.about_button.configure(state="disabled")
        self.source_statuses = []
        self.clear_source_list()
        self.run_all_button.configure(state="disabled")
        self.run_all_tooltip.text = "Save valid global settings before running sources."
        ctk.CTkLabel(
            self.source_list, text="Configuration required",
            anchor="w", justify="left",
        ).grid(row=0, column=0, columnspan=2, sticky="ew", padx=8, pady=8)

        if self.source_selection_dirty:
            self.append_activity_log(
                "Unsaved source selections discarded because configuration is invalid."
            )
        self.source_selection_dirty = False
        self.dirty_source_name = None
        self.current_selection_tree = []
        self.nointro_reviewed_fingerprint = None
        self.recovery_target = None
        self.run_source_button = None
        self.source_action_labels = {}

        self.append_activity_log("Configuration required: " + "; ".join(state.issues))
        self.render_settings(state)
        self.set_status("Configuration required. Save valid Settings to continue.")

    def ensure_configuration_ready(self):
        """Recheck configuration before navigation or a source action."""
        if self.source_running:
            return False
        state = inspect_configuration(CONFIG_FILE, PROJECT_ROOT)
        if not state.ready:
            self.enter_settings_only(state)
            return False
        if self.configuration_required:
            # A configuration may have been repaired outside the GUI.
            # Refresh explicitly instead of allowing a stale action to proceed.
            self.refresh_statuses()
            return False
        return True

    def refresh_statuses(self):
        """Refresh displayed source statuses."""
        self.append_activity_log("Refreshing source statuses.")
        self.set_status("Refreshing source statuses...")

        state = inspect_configuration(CONFIG_FILE, PROJECT_ROOT)
        if not state.ready:
            self.enter_settings_only(state)
            return

        self.configuration_required = False
        self.about_button.configure(state="normal")
        if not self.project_folders_ready:
            ensure_folders()
            self.project_folders_ready = True

        previous_source_name = self.selected_source_name
        previous_page = self.current_page

        self.source_statuses = get_all_source_statuses()
        self.current_selection_tree = []

        self.populate_left_panel()

        restored = False

        if previous_source_name:
            for status in self.source_statuses:
                if status.name == previous_source_name:
                    self.show_source(status, force_refresh=True)
                    restored = True
                    break

        if not restored:
            if previous_page == "settings":
                self.render_settings(state)
            elif previous_page == "about":
                self.show_about()
            elif previous_page == "recovery":
                self.show_recovery_panel()
            else:
                self.show_welcome()

        if self.configuration_required:
            return

        self.save_source_changes_button.configure(state="disabled")
        self.discard_source_changes_button.configure(state="disabled")

        self.update_run_all_button()

        if any(
            status.action_type == RECOVERY_REQUIRED
            for status in self.source_statuses
        ):
            self.set_status("Deployment recovery required.")
        else:
            self.set_status(f"Loaded {len(self.source_statuses)} source statuses.")

    def get_source_tooltip(self, status):
        """Return a useful explanation of a source's current status."""
        if status.action_type == RECOVERY_REQUIRED:
            return f"{status.label}: Recovery required.\n{GUI_RECOVERY_GUIDANCE}"

        if not status.enabled:
            return f"{status.label}: Not enabled."

        if status.action_type == REVIEW_REASON_TERMS_ACCEPTANCE:
            return (
                f"{status.label}: DAT-o-MATIC Terms acceptance "
                "is required before this source can run."
            )

        if status.status == "Review required":
            return (
                f"{status.label}: Review required.\n"
                f"{status.next_action}"
            )

        if status.last_outcome in FAILURE_OUTCOMES:
            message = status.last_message or status.last_outcome
            return (
                f"{status.label}: Previous run failed.\n"
                f"{message}"
            )

        if status.status == "Ready":
            return f"{status.label}: Ready to run."

        return (
            f"{status.label}: {status.status}.\n"
            f"{status.next_action}"
        )

    def update_run_all_button(self):
        """Refresh Run all availability and its explanatory tooltip."""
        if self.configuration_required:
            self.run_all_button.configure(state="disabled")
            self.run_all_tooltip.text = "Save valid global settings before running sources."
            return

        from .core import get_batch_readiness

        enabled_sources, blockers = get_batch_readiness()

        if self.source_running:
            explanation = "Another source operation is currently running."

        elif self.source_selection_dirty:
            explanation = (
                "Save or discard your source selection changes "
                "before running all sources."
            )

        elif not enabled_sources:
            explanation = "Run all unavailable: no sources are enabled."

        elif any(status.action_type == RECOVERY_REQUIRED for status in blockers):
            explanation = GUI_RECOVERY_GUIDANCE

        elif blockers:
            lines = ["Run all unavailable. Resolve these requirements:"]

            for status in blockers:
                lines.append(
                    f"{status.label}: {status.status}"
                )

            explanation = "\n".join(lines)

        else:
            explanation = (
                f"Run all {len(enabled_sources)} enabled sources "
                "sequentially."
            )

        ready = (
            bool(enabled_sources)
            and not blockers
            and not self.source_running
            and not self.source_selection_dirty
        )

        self.run_all_button.configure(
            state="normal" if ready else "disabled"
        )

        self.run_all_tooltip.text = explanation

    def populate_left_panel(self):
        """Populate the left navigation panel."""
        self.clear_source_list()

        sorted_statuses = sorted(
            self.source_statuses,
            key=lambda item: item.label.casefold(),
        )

        for row_number, status in enumerate(sorted_statuses, start=0):
            indicator = ""

            if status.action_type == RECOVERY_REQUIRED:
                indicator = WARNING_PREFIX.strip()

            elif not status.enabled:
                indicator = "\u25CB"  # Open circle: disabled source

            elif (
                str(status.status).lower() == "review required"
                or status.action_type == REVIEW_REASON_TERMS_ACCEPTANCE
            ):
                indicator = WARNING_PREFIX.strip()

            elif status.last_outcome in FAILURE_OUTCOMES:
                indicator = FAILURE_PREFIX.strip()

            indicator_label = ctk.CTkLabel(
                self.source_list,
                text=indicator,
                width=28,
                anchor="w",
            )
            indicator_label.grid(
                row=row_number,
                column=0,
                sticky="ew",
                padx=(4, 0),
                pady=(0, 4),
            )

            ToolTip(
                indicator_label,
                self.get_source_tooltip(status),
            )

            source_button = self.create_nav_button(
                self.source_list,
                text=status.label,
                command=lambda source_status=status: self.show_source(source_status),
            )

            if not status.enabled:
                source_button.configure(
                    text_color=("gray50", "gray60"),
                )

            source_button.grid(
                row=row_number,
                column=1,
                sticky="ew",
                padx=(0, 4),
                pady=(0, 4),
            )

            ToolTip(
                source_button,
                self.get_source_tooltip(status),
            )

            self.left_buttons[status.name] = source_button

    def create_nav_button(self, parent, text, command):
        """Create a navigation button."""
        return ctk.CTkButton(
            parent,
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

    def set_entry_value(self, entry_widget, value):
        """Set the value of an entry widget regardless of readonly state."""
        entry_widget.configure(state="normal")
        entry_widget.delete(0, "end")
        entry_widget.insert(0, value)
        entry_widget.configure(state="readonly")

    def adjust_keep_versions(self, amount):
        """Adjust retained DAT version count using +/- buttons."""
        if self.keep_all_versions_var.get():
            return

        current_value = int(self.keep_versions_value_var.get())
        new_value = max(1, current_value + amount)

        self.keep_versions_value_var.set(str(new_value))
        self.last_keep_versions_value = str(new_value)
        self.toggle_keep_all_versions()

    def toggle_keep_all_versions(self):
        """Enable or disable keep-version controls."""
        keep_all = self.keep_all_versions_var.get()

        if keep_all:
            current = self.keep_versions_value_var.get()
            if current != "All":
                self.last_keep_versions_value = current
            self.keep_versions_value_var.set("All")
            minus_state = plus_state = "disabled"
        else:
            self.keep_versions_value_var.set(self.last_keep_versions_value)
            minus_state = "normal" if int(self.last_keep_versions_value) > 1 else "disabled"
            plus_state = "normal"

        self.keep_versions_minus_button.configure(state=minus_state)
        self.keep_versions_plus_button.configure(state=plus_state)

    def save_settings_placeholder(self):
        """Validate and atomically save global settings via the shared setup engine."""
        if self.source_running or self.settings_state is None:
            return
        state = self.settings_state
        candidate = deepcopy(self.settings_candidate)
        candidate["romvault"]["datroot_parent"] = self.datroot_value.strip()
        candidate["romvault"]["tosort"] = self.tosort_value.strip()
        candidate["archive"]["keep_versions"] = (
            -1 if self.keep_all_versions_var.get()
            else int(self.keep_versions_value_var.get())
        )
        candidate["safety"]["allow_datroot_cleanup"] = self.allow_cleanup_var.get()
        candidate["display"]["size_units"] = (
            "decimal" if self.decimal_sizes_var.get() else "binary"
        )

        issues = validate_configuration(candidate, PROJECT_ROOT)
        if issues:
            detail = "\n".join(issues)
            self.logger.log(f"Settings save blocked: {detail}")
            self.set_status("Settings invalid. Correct the reported issues.")
            messagebox.showerror("Invalid settings", detail, parent=self.root)
            return

        try:
            backup = save_configuration(state, candidate, CONFIG_FILE, PROJECT_ROOT)
        except Exception as error:
            self.logger.log(f"Settings save failed: {error}")
            self.set_status("Settings not saved.")
            messagebox.showerror("Settings not saved", str(error), parent=self.root)
            latest = inspect_configuration(CONFIG_FILE, PROJECT_ROOT)
            if not latest.ready and latest.original != state.original:
                self.enter_settings_only(latest)
            return

        if backup is not None:
            self.logger.log(f"Previous configuration preserved: {backup}")
            self.append_activity_log(f"Previous configuration preserved: {backup.name}")

        was_required = self.configuration_required
        self.logger.log("Global settings saved.")
        self.append_activity_log("Global settings saved. No sources were started.")
        if was_required:
            self.current_page = "welcome"

        self.refresh_statuses()
        if not self.configuration_required:
            self.set_status("Settings saved.")

    def select_folder(self, entry_widget, target):
        """Open a folder picker and update an entry widget."""
        selected_folder = filedialog.askdirectory()

        if selected_folder:
            if target == "datroot":
                self.datroot_value = selected_folder
            elif target == "tosort":
                self.tosort_value = selected_folder

            self.set_entry_value(entry_widget, selected_folder)

    def load_gui_notes(self):
        """Load GUI-facing notes from the packaged template folder."""
        if not GUI_NOTES_FILE.exists():
            return {}

        return load_yaml(GUI_NOTES_FILE)

    def load_source_links(self, source_name):
        """Return centrally configured information links for a source."""
        gui_notes = self.load_gui_notes()

        return (
            gui_notes.get("sources", {})
            .get(source_name, {})
            .get("links", [])
        )

    def create_source_links(self, parent, start_row, links):
        """Display clickable information links."""
        row_number = start_row

        if not links:
            return row_number

        heading = ctk.CTkLabel(
            parent,
            text="Useful links",
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        heading.grid(
            row=row_number,
            column=0,
            columnspan=2,
            sticky="ew",
            padx=12,
            pady=(18, 4),
        )
        row_number += 1

        for link in links:
            label = link["label"]
            if link.get("local_folder") == "nointro_incoming":
                callback = lambda event: self.open_nointro_incoming_folder()
            else:
                callback = lambda event, target=link["url"]: webbrowser.open(target)

            link_label = ctk.CTkLabel(
                parent,
                text=label,
                text_color=("#1f6aa5", "#6cb6ff"),
                font=ctk.CTkFont(size=13, underline=True),
                cursor="hand2",
                anchor="w",
                width=1,
            )
            link_label.grid(
                row=row_number,
                column=0,
                columnspan=2,
                sticky="w",
                padx=12,
                pady=2,
            )

            link_label.bind(
                "<Button-1>",
                callback,
            )
            row_number += 1

        return row_number

    def open_nointro_incoming_folder(self):
        """Open the fixed Love Pack inbox in the operating system file manager."""
        try:
            folder = ensure_nointro_incoming_folder(PROJECT_ROOT)
            if sys.platform == "win32":
                os.startfile(str(folder))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except (OSError, NointroArchiveError) as error:
            messagebox.showerror(
                "No-Intro incoming folder",
                f"Could not open the incoming folder:\n\n{error}",
                parent=self.root,
            )

    def show_settings(self):
        """Open Settings, including when the configuration needs repair."""
        if self.source_running:
            return
        state = inspect_configuration(CONFIG_FILE, PROJECT_ROOT)
        if not state.ready:
            self.enter_settings_only(state)
        elif self.configuration_required:
            self.refresh_statuses()
        else:
            self.render_settings(state)

    def render_settings(self, state):
        """Render a repairable candidate without changing the saved configuration."""
        self.settings_state = state
        self.settings_candidate, reset = configuration_candidate(state)
        self.current_page = "settings"
        self.selected_source_name = None
        self.selected_source_label = None
        self.update_source_action_buttons()
        self.discard_source_changes_button.configure(state="disabled")
        self.save_source_changes_button.configure(state="disabled")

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

        config = self.settings_candidate
        gui_notes = self.load_gui_notes()

        datroot_parent = self.get_first_config_value(
            config,
            [("romvault", "datroot_parent")],
        )

        tosort = self.get_first_config_value(
            config,
            [("romvault", "tosort")],
        )

        self.datroot_value = str(datroot_parent or "")
        self.tosort_value = str(tosort or "")

        keep_versions = self.get_first_config_value(
            config,
            [("archive", "keep_versions")],
        )

        allow_cleanup = self.get_first_config_value(
            config,
            [("safety", "allow_datroot_cleanup")],
        )

        romvault_guidance = self.get_first_config_value(
            gui_notes,
            [
                ("settings", "romvault", "gui_notes"),
                ("settings", "romvault", "guidance_notes"),
            ],
        ) or self.get_first_config_value(
            config,
            [
                ("romvault", "guidance_notes"),
                ("romvault", "notes"),
                ("romvault", "metadata", "guidance_notes"),
            ],
        )

        archive_guidance = self.get_first_config_value(
            gui_notes,
            [
                ("settings", "archive", "gui_notes"),
                ("settings", "archive", "guidance_notes"),
            ],
        ) or self.get_first_config_value(
            config,
            [
                ("archive", "guidance_notes"),
                ("archive", "notes"),
                ("archive", "metadata", "guidance_notes"),
            ],
        )

        safety_guidance = self.get_first_config_value(
            gui_notes,
            [
                ("settings", "safety", "gui_notes"),
                ("settings", "safety", "guidance_notes"),
            ],
        ) or self.get_first_config_value(
            config,
            [
                ("safety", "guidance_notes"),
                ("safety", "notes"),
                ("safety", "metadata", "guidance_notes"),
            ],
        )

        row_number = 0
        if self.configuration_required:
            guidance = (
                "Choose valid destination folders and save Settings to unlock the sources. "
                "No acquisition or deployment will begin automatically.\n\n"
                + "\n".join(f"- {issue}" for issue in state.issues)
            )
            if reset:
                guidance += "\n\nInvalid preferences will use template defaults: " + ", ".join(reset)
            if not state.repairable:
                guidance += "\n\nRepair the inaccessible configuration manually, then select Refresh."
            elif state.original is not None:
                guidance += "\n\nThe previous configuration will be backed up when you save."
            guidance += (
                "\n\nIf deployment recovery is needed before setup, use "
                "python -m dat_curator recovery."
            )
            self.create_section(
                content, row_number, "Configuration required", guidance, columnspan=3,
            )
            row_number += 2

        self.create_section(
            content,
            row_number,
            "DAT deployment folders",
            self.format_metadata_value(
                romvault_guidance
                or "Choose the destination folders used for DAT deployment "
                   "and supported ancillary files."
            ) + "\n\n" + SETUP_GUIDANCE,
            columnspan=3,
        )
        row_number += 2

        datroot_label = ctk.CTkLabel(
            content,
            text="DatRoot parent folder:",
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        datroot_label.grid(row=row_number, column=0, sticky="w", padx=12, pady=8)

        self.datroot_entry = ctk.CTkEntry(content)
        self.datroot_entry.grid(row=row_number, column=1, sticky="ew", padx=12, pady=8)
        self.set_entry_value(self.datroot_entry, str(datroot_parent or ""))
        self.datroot_entry.configure(state="readonly")

        datroot_browse = ctk.CTkButton(
            content,
            text="Browse",
            width=100,
            command=lambda: self.select_folder(self.datroot_entry, "datroot"),
        )
        datroot_browse.grid(row=row_number, column=2, padx=(0, 12), pady=8)

        row_number += 1

        tosort_label = ctk.CTkLabel(
            content,
            text="ToSort folder:",
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        tosort_label.grid(row=row_number, column=0, sticky="w", padx=12, pady=8)

        self.tosort_entry = ctk.CTkEntry(content)
        self.tosort_entry.grid(row=row_number, column=1, sticky="ew", padx=12, pady=8)
        self.set_entry_value(self.tosort_entry, str(tosort or ""))
        self.tosort_entry.configure(state="readonly")

        tosort_browse = ctk.CTkButton(
            content,
            text="Browse",
            width=100,
            command=lambda: self.select_folder(self.tosort_entry, "tosort"),
        )
        tosort_browse.grid(row=row_number, column=2, padx=(0, 12), pady=8)

        row_number += 1

        self.create_section(
            content,
            row_number,
            "DAT archive retention",
            self.format_metadata_value(
                archive_guidance
                or "Choose how many archived DAT versions should be retained."
            ),
            columnspan=3,
        )
        row_number += 2

        keep_all_initial = keep_versions == -1

        if isinstance(keep_versions, int) and keep_versions > 0:
            self.last_keep_versions_value = str(keep_versions)
        else:
            self.last_keep_versions_value = "5"

        self.keep_all_versions_var = ctk.BooleanVar(value=keep_all_initial)
        self.keep_versions_value_var = ctk.StringVar(
            value=self.last_keep_versions_value
        )

        keep_versions_row = ctk.CTkFrame(content, fg_color="transparent")
        keep_versions_row.grid(
            row=row_number,
            column=0,
            columnspan=3,
            sticky="w",
            padx=12,
            pady=(8, 8),
        )

        keep_all_checkbox = ctk.CTkCheckBox(
            keep_versions_row,
            text="Keep all DAT versions",
            variable=self.keep_all_versions_var,
            command=self.toggle_keep_all_versions,
        )
        keep_all_checkbox.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))

        keep_versions_label = ctk.CTkLabel(
            keep_versions_row,
            text="Archived versions to keep:",
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        keep_versions_label.grid(row=1, column=0, sticky="w", padx=(0, 12))

        keep_versions_frame = ctk.CTkFrame(
            keep_versions_row,
            fg_color="transparent",
        )
        keep_versions_frame.grid(row=1, column=1, sticky="w")

        self.keep_versions_minus_button = ctk.CTkButton(
            keep_versions_frame,
            text="-",
            width=36,
            command=lambda: self.adjust_keep_versions(-1),
        )
        self.keep_versions_minus_button.grid(row=0, column=0, padx=(0, 6))

        self.keep_versions_value_label = ctk.CTkLabel(
            keep_versions_frame,
            textvariable=self.keep_versions_value_var,
            width=50,
            anchor="center",
        )
        self.keep_versions_value_label.grid(row=0, column=1, padx=(0, 6))

        self.keep_versions_plus_button = ctk.CTkButton(
            keep_versions_frame,
            text="+",
            width=36,
            command=lambda: self.adjust_keep_versions(1),
        )
        self.keep_versions_plus_button.grid(row=0, column=2)

        self.toggle_keep_all_versions()

        row_number += 1

        self.create_section(
            content,
            row_number,
            "Safety",
            self.format_metadata_value(
                safety_guidance
                or "Allow removal of verified, previously owned DATs that are no longer "
                   "required. Unrelated files and externally modified DATs are protected."
            ),
            columnspan=3,
        )
        row_number += 2

        self.allow_cleanup_var = ctk.BooleanVar(value=bool(allow_cleanup))

        cleanup_checkbox = ctk.CTkCheckBox(
            content,
            text="Allow removal of obsolete owned DATs",
            variable=self.allow_cleanup_var,
        )
        cleanup_checkbox.grid(
            row=row_number,
            column=0,
            columnspan=3,
            sticky="w",
            padx=12,
            pady=(8, 8),
        )

        row_number += 1

        self.create_section(
            content, row_number, "DAT statistics display",
            "Choose the units used for declared DAT sizes. Binary uses powers of "
            "1024 (KiB, MiB, GiB, TiB); decimal uses powers of 1000 (kB, MB, GB, TB).",
            columnspan=3,
        )
        row_number += 2
        self.decimal_sizes_var = ctk.BooleanVar(
            value=self.get_first_config_value(config, [("display", "size_units")]) == "decimal",
        )
        ctk.CTkCheckBox(
            content, text="Use decimal size units",
            variable=self.decimal_sizes_var,
        ).grid(row=row_number, column=0, columnspan=3, sticky="w", padx=12, pady=(8, 8))
        row_number += 1

        save_button = ctk.CTkButton(
            content,
            text="Save settings",
            state="normal" if state.repairable else "disabled",
            command=self.save_settings_placeholder,
        )
        save_button.grid(
            row=row_number,
            column=0,
            sticky="w",
            padx=12,
            pady=(24, 12),
        )

        if not self.configuration_required:
            self.create_transaction_maintenance_section(content, row_number + 1)
        self.set_status("Configuration required." if self.configuration_required else "Selected Settings.")

    def create_transaction_maintenance_section(self, content, row_number):
        """Place maintenance actions below the ordinary settings form."""
        self.create_section(
            content, row_number, "Transaction maintenance",
            "Completed deployments normally release temporary staging and recovery "
            "copies automatically. Inspect or reclaim any remaining verified payloads "
            "without changing DAT archives, DatRoot, ToSort or historical journals. "
            "Unfinished transactions must be resolved first.",
            columnspan=3,
        )
        buttons = ctk.CTkFrame(content, fg_color="transparent")
        buttons.grid(row=row_number + 2, column=0, columnspan=3,
                     sticky="w", padx=12, pady=(8, 8))
        ctk.CTkButton(
            buttons, text="Inspect transaction storage",
            command=lambda: self.start_transaction_maintenance(False),
        ).grid(row=0, column=0, padx=(0, 8))
        ctk.CTkButton(
            buttons, text="Reclaim temporary storage",
            command=lambda: self.start_transaction_maintenance(True),
        ).grid(row=0, column=1)
        self.maintenance_report = self.create_section(
            content, row_number + 3, "Maintenance report",
            "Select Inspect transaction storage for a read-only verification.",
            columnspan=3,
        )

    def start_transaction_maintenance(self, apply):
        """Run maintenance without rebuilding or saving the Settings form."""
        if not self.ensure_configuration_ready():
            return
        if self.source_running or self.current_page != "settings":
            return
        if self.source_selection_dirty:
            self.set_status("Save or discard source selection changes before transaction maintenance.")
            return

        self.maintenance_report.configure(text="Verifying completed transaction payloads...")
        self.source_running = True
        self.set_status("Verifying transaction storage...")
        self.set_running_controls_locked(True)
        self.source_worker = threading.Thread(
            target=self.run_transaction_maintenance_worker,
            args=(apply,), daemon=False,
        )
        self.source_worker.start()

    def run_transaction_maintenance_worker(self, apply):
        """Use the CLI maintenance engine with the existing confirmation queue."""
        self.run_confirmed_operation_worker(
            "prune",
            lambda emit, confirm: run_terminal_prune(
                PROJECT_ROOT, apply=apply, emit=emit, confirm=confirm,
            ),
            "maintenance_finished" if apply else "maintenance_inspected",
            "maintenance_stopped",
        )

    def show_source(self, status, force_refresh=False):
        """Show selected source details."""
        if not self.ensure_configuration_ready():
            return

        if (
            self.selected_source_name == status.name
            and not self.source_selection_dirty
            and not force_refresh
        ):
            self.activate_scroll_target(
                getattr(self.right_panel, "_scroll_target", None),
            )
            return

        if (
            self.source_selection_dirty
            and self.dirty_source_name != status.name
        ):
            if not self.confirm_switch_away_from_dirty_source(status.label):
                return

        self.current_page = "source"
        self.selected_source_name = status.name
        self.selected_source_label = status.label
        self.select_left_button(status.name)
        self.update_source_action_buttons(status)

        self.clear_right_panel()
        self.initial_review_snapshot = self.get_initial_selection_review(status)

        heading = ctk.CTkFrame(self.right_panel, fg_color="transparent")
        heading.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 8))
        heading.grid_columnconfigure(0, weight=1)

        title = ctk.CTkLabel(
            heading,
            text=(f"{status.label} [DISABLED]" if not status.enabled else status.label),
            font=ctk.CTkFont(size=20, weight="bold"),
            anchor="w",
        )
        title.grid(row=0, column=0, sticky="w")

        actions = ctk.CTkFrame(heading, fg_color="transparent")
        actions.grid(row=0, column=1, sticky="e")

        review_required = str(status.status).lower() == "review required"
        terms_required = (
            status.action_type == REVIEW_REASON_TERMS_ACCEPTANCE
        )

        recovery_required = status.action_type == RECOVERY_REQUIRED
        run_state = (
            "normal"
            if (
                status.enabled and not review_required and not terms_required
                and not recovery_required
            )
            else "disabled"
        )

        self.run_source_button = ctk.CTkButton(
            actions,
            text="Run source",
            width=130,
            state=run_state,
            command=self.run_selected_source_placeholder,
        )
        self.run_source_button.grid(row=0, column=0, padx=(0, 10))

        self.review_complete_button = ctk.CTkButton(
            actions,
            text="Mark review complete",
            width=170,
            state="disabled",
            command=self.review_source_changes_placeholder,
        )
        self.review_complete_button.grid(row=0, column=1)

        content_outer, content = self.create_scrollable_content_panel(self.right_panel)
        content_outer.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
        content.grid_columnconfigure(1, weight=1)

        row_number = 0

        selection_tree = load_source_selection_tree(status.name)
        self.current_selection_tree = selection_tree["tree"]

        self.create_source_action_card(
            content,
            row_number,
            status,
            self.current_selection_tree,
        )
        self.update_run_state_for_selection_changes()

        row_number += 1

        if recovery_required:
            self.create_section(
                content, row_number, "Deployment recovery required",
                status.detail + "\n\n" + GUI_RECOVERY_GUIDANCE,
            )
            row_number += 2
            ctk.CTkButton(
                content, text="Inspect recovery", command=self.start_recovery_inspection,
            ).grid(row=row_number, column=0, sticky="w", padx=12, pady=(4, 8))
            row_number += 1

        elif str(status.status).lower() == "review required":
            row_number = self.create_review_gate_panel(
                content,
                row_number,
                status,
            )

        elif status.last_outcome in FAILURE_OUTCOMES:
            row_number = self.create_last_run_failure_panel(
                content,
                row_number,
                status,
            )

        # GUI guidance is maintained independently of source YAML metadata.
        gui_notes = self.load_gui_notes()
        source_notes = gui_notes.get("sources", {}).get(status.name, {})

        row_number = self.create_collapsible_source_guidance(
            content,
            row_number,
            source_notes,
        )

        # These No-Intro controls remain visible in their existing two-column layout.
        if status.name == "nointro":
            row_number = self.create_nointro_options_panel(
                content,
                row_number,
            )

        if status.name == "mame" and (SOURCES_DIR / "mame.yaml").exists():
            row_number = self.create_mame_options_panel(content, row_number)

        if status.name == "hbmame" and (SOURCES_DIR / "hbmame.yaml").exists():
            # Its first-stage review already contains the naming checkbox.
            if not review_required or read_hbmame_initial_option(SOURCES_DIR / "hbmame.yaml") is None:
                row_number = self.create_hbmame_options_panel(content, row_number)

        if status.name == "redump":
            row_number = self.create_redump_options_panel(content, row_number)

        # The Selection tree is deliberately the last section for every source.
        if self.current_selection_tree:
            self.create_selection_tree_widget(
                content,
                row_number,
                self.current_selection_tree,
            )

        self.set_status(f"Selected {status.label} - {status.status}.")
        self.append_activity_log(f"Selected source: {status.label}.")
        content.update_idletasks()

    def create_collapsible_source_guidance(
        self, parent, row_number, source_notes
    ):
        """Show GUI-specific source information in a collapsible panel."""
        frame = ctk.CTkFrame(parent)
        frame.grid(
            row=row_number,
            column=0,
            columnspan=2,
            sticky="ew",
            padx=12,
            pady=(3, 3),
        )
        frame.grid_columnconfigure(0, weight=1)

        details = ctk.CTkFrame(frame, fg_color="transparent")
        details.grid_columnconfigure(1, weight=1)

        populated = False
        expanded = False

        def toggle():
            nonlocal populated, expanded
            expanded = not expanded

            if expanded:
                if not populated:
                    detail_row = 0

                    overview = source_notes.get("overview")
                    usage = source_notes.get("dat_curator_usage")
                    links = source_notes.get("links", [])

                    if overview:
                        self.create_section(
                            details,
                            detail_row,
                            "About this source",
                            self.format_metadata_value(overview),
                        )
                        detail_row += 2

                    if usage:
                        self.create_section(
                            details,
                            detail_row,
                            "How dat-curator uses this source",
                            self.format_metadata_value(usage),
                        )
                        detail_row += 2

                    if links:
                        detail_row = self.create_source_links(
                            details,
                            detail_row,
                            links,
                        )

                    if not overview and not usage and not links:
                        self.create_section(
                            details,
                            detail_row,
                            "Information",
                            "No additional information is available "
                            "for this source.",
                        )

                    populated = True

                details.grid(
                    row=1,
                    column=0,
                    sticky="ew",
                    pady=(0, 8),
                )
                toggle_button.configure(
                    text="▼ Source information and guidance"
                )
            else:
                details.grid_remove()
                toggle_button.configure(
                    text="▶ Source information and guidance"
                )

        toggle_button = ctk.CTkButton(
            frame,
            text="▶ Source information and guidance",
            command=toggle,
            anchor="w",
            fg_color="transparent",
            hover_color=("gray80", "gray30"),
            text_color=("gray10", "gray90"),
        )
        toggle_button.grid(
            row=0,
            column=0,
            sticky="ew",
            padx=8,
            pady=3,
        )

        return row_number + 1

    def create_redump_options_panel(self, parent, row_number):
        """Show optional companion ZIP downloads without another heading."""
        # Redump creates its source YAML on the first inventory run, not
        # when the source is selected or enabled. Defer these editable
        # preferences until that file exists.
        try:
            options = read_redump_options(SOURCES_DIR / "redump.yaml")
        except FileNotFoundError:
            return row_number
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row_number, column=0, columnspan=2,
                   sticky="ew", padx=12, pady=(4, 4))
        frame.grid_columnconfigure(0, weight=1, uniform="redump")
        frame.grid_columnconfigure(1, weight=1, uniform="redump")

        self.redump_cues_var = ctk.BooleanVar(value=options["download_cuesheets"])
        self.redump_sbi_var = ctk.BooleanVar(value=options["download_sbi"])
        for column, label, key, variable in (
            (0, "Download available CUE archives", "download_cuesheets", self.redump_cues_var),
            (1, "Download available SBI archives", "download_sbi", self.redump_sbi_var),
        ):
            checkbox = ctk.CTkCheckBox(
                frame, text=label, variable=variable,
                command=lambda option=key, selected=variable: self.on_redump_option_changed(option, selected),
            )
            checkbox.grid(row=0, column=column, sticky="w", padx=12, pady=(12, 6))

        cues_notice = ctk.CTkLabel(
            frame,
            text=(
                "Deliver the available CUE ZIP once per DAT version to the configured ToSort folder. "
                "Changes to this option are saved immediately."
            ),
            anchor="nw",
            justify="left",
            wraplength=330,
        )
        cues_notice.grid(
            row=1,
            column=0,
            sticky="ew",
            padx=(12, 8),
            pady=(0, 10),
        )

        sbi_notice = ctk.CTkLabel(
            frame,
            text=(
                "Deliver the available SBI ZIP once per DAT version to the configured ToSort folder. "
                "Changes to this option are saved immediately."
            ),
            anchor="nw",
            justify="left",
            wraplength=330,
        )
        sbi_notice.grid(
            row=1,
            column=1,
            sticky="ew",
            padx=(8, 12),
            pady=(0, 10),
        )
        return row_number + 1

    def on_redump_option_changed(self, option, variable):
        """Save a Redump preference and restore the checkbox if it fails."""
        if not self.ensure_configuration_ready():
            return
        value = variable.get()
        try:
            save_redump_option(SOURCES_DIR / "redump.yaml", option, value)
        except Exception as error:
            variable.set(not value)
            self.logger.log(f"Failed to save Redump option {option}: {error}")
            self.set_status("Failed to save Redump setting.")
            messagebox.showerror(
                "Redump configuration", f"Could not save the setting:\n\n{error}",
                parent=self.root,
            )
            return
        self.logger.log(f"Saved Redump setting {option}: {value}.")
        self.append_activity_log(f"Saved Redump setting: {option} = {value}.")
        self.set_status("Redump setting saved.")

    def create_mame_options_panel(self, parent, row_number):
        """Show the persistent folder naming preference and Update set guidance."""
        path = SOURCES_DIR / "mame.yaml"
        variable = ctk.BooleanVar(value=read_mame_options(path)[STRIP_KEY])
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row_number, column=0, columnspan=2, sticky="ew", padx=12, pady=(4, 4))
        frame.grid_columnconfigure(0, weight=1)
        self.folder_naming_checkbox = ctk.CTkCheckBox(
            frame, text="Strip versions from non-update folder names",
            variable=variable,
            state="disabled" if self.source_selection_dirty else "normal",
            command=lambda: self.on_mame_option_changed(STRIP_KEY, variable),
        )
        self.folder_naming_checkbox.grid(row=0, column=0, sticky="w", padx=12, pady=(12, 6))
        ctk.CTkLabel(
            frame,
            text=(
                "Changes are saved immediately. DatRoot folder changes take effect on the "
                "next successful source run; custom names and Update set ranges are preserved. "
                "Removing obsolete owned DATs and their empty folders requires cleanup permission. "
                "Save or discard selection changes before changing this setting."
            ),
            anchor="nw", justify="left", wraplength=650,
        ).grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 10))
        ctk.CTkLabel(
            frame,
            text=(
                "Choose Update sets in the selection tree below. Saved choices follow newer "
                "version ranges automatically; standard and dir2dat variants are independent."
            ),
            anchor="nw", justify="left", wraplength=650,
        ).grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 10))
        return row_number + 1

    def create_hbmame_options_panel(self, parent, row_number):
        """Show the persistent HBMAME folder naming preference."""
        path = SOURCES_DIR / "hbmame.yaml"
        variable = ctk.BooleanVar(value=read_hbmame_strip_versions_setting(path))
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row_number, column=0, columnspan=2, sticky="ew", padx=12, pady=(4, 4))
        frame.grid_columnconfigure(0, weight=1)
        self.folder_naming_checkbox = ctk.CTkCheckBox(
            frame, text="Strip versions from non-update folder names",
            variable=variable,
            state="disabled" if self.source_selection_dirty else "normal",
            command=lambda: self.on_folder_naming_option_changed("HBMAME", variable),
        )
        self.folder_naming_checkbox.grid(row=0, column=0, sticky="w", padx=12, pady=(12, 6))
        ctk.CTkLabel(
            frame,
            text=(
                "Changes are saved immediately. DatRoot folder changes take effect on the "
                "next successful source run; custom names and Update set ranges are preserved. "
                "Removing obsolete owned DATs and their empty folders requires cleanup permission. "
                "Save or discard selection changes before changing this setting."
            ),
            anchor="nw", justify="left", wraplength=650,
        ).grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 10))
        return row_number + 1

    def on_folder_naming_option_changed(self, source_label, variable):
        """Save the naming policy and reload mappings without losing selections."""
        if not self.ensure_configuration_ready():
            return
        value = variable.get()
        if self.source_selection_dirty:
            variable.set(not value)
            self.set_status("Save or discard source selections before changing folder naming.")
            return
        source_name = source_label.lower()
        try:
            save_mame_option(
                SOURCES_DIR / f"{source_name}.yaml", STRIP_KEY, value,
                source_label=source_label,
            )
        except Exception as error:
            variable.set(not value)
            self.logger.log(f"Failed to save {source_label} folder naming: {error}")
            self.set_status(f"Failed to save {source_label} folder naming.")
            messagebox.showerror(f"{source_label} configuration", str(error), parent=self.root)
            return

        # Selection nodes contain destination values as well as check states.
        # Reload them so a later Save cannot restore previous folder names.
        for status in self.source_statuses:
            if status.name == source_name:
                self.show_source(status, force_refresh=True)
                break
        self.logger.log(f"Saved {source_label} folder naming preference: strip versions = {value}.")
        self.append_activity_log(f"Saved {source_label} folder naming preference: strip versions = {value}.")
        self.set_status(f"{source_label} folder naming preference saved.")

    def on_mame_option_changed(self, option, variable):
        """Only the MAME folder naming preference remains editable here."""
        if option == STRIP_KEY:
            self.on_folder_naming_option_changed("MAME", variable)
        elif self.ensure_configuration_ready():
            self.set_status("Choose MAME Update sets in the selection tree.")

    def create_nointro_options_panel(self, parent, row_number):
        """Display No-Intro-specific configuration options."""
        config = load_yaml(CONFIG_FILE)

        enabled = (
            config.get("sources", {})
            .get("nointro", {})
            .get("check_supplemental_dats", False)
        )

        if not isinstance(enabled, bool):
            raise ValueError(
                "Invalid No-Intro supplemental checking setting."
            )

        frame = ctk.CTkFrame(parent)
        frame.grid(
            row=row_number,
            column=0,
            columnspan=2,
            sticky="ew",
            padx=12,
            pady=(3, 4),
        )

        frame.grid_columnconfigure(0, weight=1, uniform="nointro")
        frame.grid_columnconfigure(1, weight=1, uniform="nointro")

        # LEFT COLUMN: Supplemental DAT checking.
        supplemental_frame = ctk.CTkFrame(
            frame,
            fg_color="transparent",
        )
        supplemental_frame.grid(
            row=0,
            column=0,
            sticky="nsew",
            padx=(12, 16),
            pady=(0, 12),
        )
        supplemental_frame.grid_columnconfigure(0, weight=1)

        supplemental_title = ctk.CTkLabel(
            supplemental_frame,
            text="Supplemental DATs",
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        supplemental_title.grid(
            row=0,
            column=0,
            sticky="ew",
            pady=(0, 8),
        )

        self.nointro_supplemental_var = ctk.BooleanVar(
            value=enabled
        )

        checkbox = ctk.CTkCheckBox(
            supplemental_frame,
            text="Check for supplemental DATs",
            variable=self.nointro_supplemental_var,
            command=self.on_nointro_supplemental_changed,
        )
        checkbox.grid(
            row=1,
            column=0,
            sticky="w",
            pady=(0, 8),
        )

        supplemental_description = ctk.CTkLabel(
            supplemental_frame,
            text=(
                "Check DAT-o-MATIC for DATs not included "
                "in the Love Pack, e.g. Nokia - N-Gage (20081203).\n"
                "Changes are saved immediately."
            ),
            anchor="nw",
            justify="left",
            wraplength=330,
        )
        supplemental_description.grid(
            row=2,
            column=0,
            sticky="ew",
        )

        # RIGHT COLUMN: DAT-o-MATIC Terms.
        terms_frame = ctk.CTkFrame(
            frame,
            fg_color="transparent",
        )
        terms_frame.grid(
            row=0,
            column=1,
            sticky="nsew",
            padx=(16, 12),
            pady=(0, 12),
        )
        terms_frame.grid_columnconfigure(0, weight=1)

        terms_title = ctk.CTkLabel(
            terms_frame,
            text="DAT-o-MATIC Terms and Conditions",
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        terms_title.grid(
            row=0,
            column=0,
            sticky="ew",
            pady=(0, 8),
        )

        terms_description = ctk.CTkLabel(
            terms_frame,
            text=(
                "DAT-o-MATIC requires explicit Terms acceptance "
                "when checking for supplemental DATs."
            ),
            anchor="nw",
            justify="left",
            wraplength=330,
        )
        terms_description.grid(
            row=1,
            column=0,
            sticky="ew",
            pady=(0, 8),
        )

        terms_buttons = ctk.CTkFrame(
            terms_frame,
            fg_color="transparent",
        )
        terms_buttons.grid(
            row=2,
            column=0,
            sticky="w",
        )

        self.nointro_terms_review_button = ctk.CTkButton(
            terms_buttons,
            text="Review Terms",
            width=130,
            command=self.open_nointro_terms,
        )
        self.nointro_terms_review_button.grid(
            row=0,
            column=0,
            padx=(0, 8),
        )

        self.nointro_terms_accept_button = ctk.CTkButton(
            terms_buttons,
            text="Accept Terms",
            width=130,
            command=self.on_nointro_accept_terms,
        )
        self.nointro_terms_accept_button.grid(
            row=0,
            column=1,
        )

        self.update_nointro_terms_controls()

        return row_number + 1

    def update_nointro_terms_controls(self):
        """Reflect the shared Terms requirement and review state."""
        available = (
            self.nointro_supplemental_var.get()
            and not self.source_running
        )

        acceptance_pending = nointro_terms_acceptance_pending(
            STATE_DIR
        )

        review_state = "normal" if available else "disabled"

        accept_state = (
            "normal"
            if (
                available
                and acceptance_pending
                and self.nointro_reviewed_fingerprint is not None
            )
            else "disabled"
        )

        self.nointro_terms_review_button.configure(
            state=review_state
        )
        self.nointro_terms_accept_button.configure(
            state=accept_state
        )

    def open_nointro_terms(self):
        """Begin reviewing the current DAT-o-MATIC Terms."""
        if not self.ensure_configuration_ready():
            return
        if (
            not self.nointro_supplemental_var.get()
            or self.source_running
        ):
            return

        # A previous acknowledgement cannot authorise a new review.
        self.nointro_reviewed_fingerprint = None

        self.source_running = True
        self.running_source_label = "DAT-o-MATIC Terms review"

        self.set_status("Checking the current DAT-o-MATIC Terms...")
        self.append_activity_log(
            "Checking DAT-o-MATIC Terms for review."
        )

        self.source_worker = threading.Thread(
            target=self.run_nointro_terms_review_worker,
            daemon=False,
        )

        self.set_running_controls_locked(True)
        self.source_worker.start()

    def run_nointro_terms_review_worker(self):
        """Retrieve the Terms fingerprint without accepting anything."""
        try:
            cookie_path = (
                CACHE_DIR
                / "nointro"
                / "datomatic_cookies.txt"
            )

            session = NointroSession(cookie_path)

            fingerprint = fetch_current_terms_fingerprint(
                session
            )

            self.source_result_queue.put(
                ("terms_review_ready", fingerprint)
            )

        except Exception as error:
            self.source_result_queue.put(
                ("terms_review_failed", error)
            )


    def on_nointro_accept_terms(self):
        """Request explicit consent before submitting Terms."""
        if not self.ensure_configuration_ready():
            return
        if not self.nointro_supplemental_var.get():
            self.set_status(
                "Enable supplemental DAT checking first."
            )
            return

        if self.source_running:
            self.set_status(
                "Wait for the current operation to finish."
            )
            return

        if not nointro_terms_acceptance_pending(STATE_DIR):
            self.set_status(
                "No outstanding DAT-o-MATIC Terms acceptance "
                "requirement is recorded."
            )
            self.update_nointro_terms_controls()
            return

        if self.nointro_reviewed_fingerprint is None:
            self.set_status(
                "Review and acknowledge the DAT-o-MATIC "
                "Terms before accepting."
            )
            self.update_nointro_terms_controls()
            return

        confirmed = messagebox.askyesno(
            "Accept DAT-o-MATIC Terms",
            (
                "Do you agree to the current DAT-o-MATIC "
                "Terms and Conditions?\n\n"
                f"{DATOMATIC_TERMS_URL}\n\n"
                "If these Terms are new or have changed, "
                "you must review and acknowledge them first.\n\n"
                "Submit your acceptance now?"
            ),
            parent=self.root,
        )

        if not confirmed:
            self.set_status(
                "DAT-o-MATIC Terms acceptance cancelled."
            )
            self.append_activity_log(
                "DAT-o-MATIC Terms acceptance cancelled."
            )
            return

        # Capture the acknowledged version before starting the worker.
        reviewed_fingerprint = self.nointro_reviewed_fingerprint

        self.source_running = True
        self.running_source_label = "DAT-o-MATIC Terms"

        self.set_status(
            "Submitting DAT-o-MATIC Terms acceptance..."
        )
        self.append_activity_log(
            "Submitting DAT-o-MATIC Terms acceptance."
        )

        self.source_worker = threading.Thread(
            target=self.run_nointro_terms_worker,
            args=(reviewed_fingerprint,),
            daemon=False,
        )

        self.set_running_controls_locked(True)
        self.source_worker.start()

    def run_nointro_terms_worker(self, reviewed_fingerprint=None):
        """Submit and verify an outstanding Terms requirement."""
        try:
            if not nointro_terms_acceptance_pending(STATE_DIR):
                raise RuntimeError(
                    "No outstanding DAT-o-MATIC Terms acceptance "
                    "requirement is recorded."
                )

            if reviewed_fingerprint is None:
                raise TermsReviewRequired(
                    "Review and acknowledge the current "
                    "DAT-o-MATIC Terms before acceptance."
                )

            cookie_path = (
                CACHE_DIR
                / "nointro"
                / "datomatic_cookies.txt"
            )

            acceptance_path = (
                CACHE_DIR
                / "nointro"
                / "terms_acceptance.json"
            )

            session = NointroSession(cookie_path)

            accepted = accept_current_terms(
                session,
                acceptance_path,
                confirmed=True,
                reviewed_fingerprint=reviewed_fingerprint,
            )

            if accepted is not True:
                raise RuntimeError(
                    "DAT-o-MATIC Terms acceptance "
                    "could not be verified."
                )

            resolve_nointro_terms_acceptance(STATE_DIR)

            self.source_result_queue.put(
                ("terms_completed", True)
            )

        except Exception as error:
            self.source_result_queue.put(
                ("terms_failed", error)
            )

    def on_nointro_supplemental_changed(self):
        """Save the No-Intro supplemental checking preference."""
        if not self.ensure_configuration_ready():
            return
        enabled = self.nointro_supplemental_var.get()

        try:
            set_nointro_supplemental_checking(
                CONFIG_FILE,
                enabled,
            )

        except Exception as error:
            # Restore the previous checkbox state on failure.
            self.nointro_supplemental_var.set(not enabled)
            self.update_nointro_terms_controls()

            self.logger.log(
                f"Failed to save No-Intro supplemental setting: {error}"
            )
            self.set_status(
                "Failed to save No-Intro supplemental setting."
            )

            messagebox.showerror(
                "No-Intro configuration",
                f"Could not save the setting:\n\n{error}",
                parent=self.root,
            )
            return

        # Enable or disable the Terms actions immediately.
        self.update_nointro_terms_controls()

        state = "enabled" if enabled else "disabled"

        self.logger.log(
            f"No-Intro supplemental DAT checking {state}."
        )
        self.append_activity_log(
            f"No-Intro supplemental DAT checking {state}."
        )
        self.set_status(
            f"No-Intro supplemental DAT checking {state}."
        )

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
        """Load source overview guidance for the GUI."""
        gui_notes = self.load_gui_notes()

        gui_guidance = self.get_first_config_value(
            gui_notes,
            [
                ("sources", source_name, "overview"),
                ("sources", source_name, "gui_notes"),
                ("sources", source_name, "guidance_notes"),
            ],
        )

        if gui_guidance:
            return gui_guidance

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

    def find_scroll_canvas(self, widget):
        """Find the scrollable canvas containing a widget."""
        while widget is not None:
            canvas = getattr(widget, "_scroll_canvas", None)

            if canvas is not None:
                return canvas

            widget = widget.master

        return None

    def create_section(self, parent, row_number, title, text, *, columnspan=2):
        """Create a titled, automatically wrapping information section."""
        title_label = ctk.CTkLabel(
            parent,
            text=title,
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        title_label.grid(
            row=row_number,
            column=0,
            columnspan=columnspan,
            sticky="ew",
            padx=12,
            pady=(12, 4),
        )

        colours = self.get_theme_colours()

        body_message = tk.Message(
            parent,
            text=text,
            width=400,
            anchor="nw",
            justify="left",
            font=("Segoe UI", 11),
            background=self.section_background(parent),
            foreground=colours["text_fg"],
            borderwidth=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        body_message._dat_curator_theme_role = "message"
        body_message.grid(
            row=row_number + 1,
            column=0,
            columnspan=columnspan,
            sticky="w",
            padx=12,
            pady=(0, 6),
        )

        scroll_canvas = self.find_scroll_canvas(parent)

        if scroll_canvas is not None:
            def update_message_width(_event=None):
                """Adjust paragraph width to the visible canvas."""
                if not body_message.winfo_exists():
                    return

                available_width = max(
                    160,
                    scroll_canvas.winfo_width() - 100,
                )

                if body_message.cget("width") != available_width:
                    body_message.configure(width=available_width)

            scroll_canvas.bind(
                "<Configure>",
                update_message_width,
                add="+",
            )

            self.root.after_idle(update_message_width)

        return body_message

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

    def set_current_source_enabled(self, enabled):
        """Enable or disable the selected source."""
        if not self.ensure_configuration_ready():
            return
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

            if section_name in {"download", "skip", "unavailable"}:
                continue

            if source_name == "redump" and section_name == "settings":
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

        if section_name in {"download", "skip", "unavailable"}:
            return []

        if section_name == "destinations":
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

    def create_scroll_controls(self, parent, target):
        """Create a themed scrollbar with native auto-repeat arrow buttons."""
        controls = ctk.CTkFrame(parent, fg_color="transparent")
        controls.grid_rowconfigure(1, weight=1)
        controls.grid_columnconfigure(0, weight=1)

        colours = self.get_theme_colours()
        dark = ctk.get_appearance_mode() == "Dark"
        for row, symbol, direction in ((0, "▲", -1), (2, "▼", 1)):
            button = tk.Button(
                controls,
                text=symbol,
                command=lambda step=direction: self.scroll_units(target, step),
                font=("Segoe UI", 9),
                width=2,
                padx=0,
                pady=0,
                borderwidth=0,
                highlightthickness=1,
                highlightbackground=colours["canvas_bg"],
                highlightcolor=colours["canvas_bg"],
                relief="flat",
                background=colours["canvas_bg"],
                foreground=colours["text_fg"],
                activebackground="#444444" if dark else "#dcdcdc",
                activeforeground=colours["text_fg"],
                repeatdelay=350,
                repeatinterval=75,
                takefocus=False,
            )
            button._dat_curator_theme_role = "scroll_arrow"
            button.grid(row=row, column=0, sticky="ew")

        scrollbar = ctk.CTkScrollbar(
            controls, orientation="vertical", command=target.yview,
        )
        scrollbar.grid(row=1, column=0, sticky="ns")
        target.configure(yscrollcommand=scrollbar.set)
        return controls

    def scroll_units(self, target, direction):
        """Move a live scroll target by one increment."""
        if target.winfo_exists():
            target.yview_scroll(direction, "units")

    def scroll_target_for_widget(self, widget):
        """Find the enclosing scroll pane, including its child controls."""
        while widget is not None:
            target = getattr(widget, "_scroll_target", None)
            if target is not None:
                return target if target.winfo_exists() else None
            widget = getattr(widget, "master", None)
        return None

    def is_scroll_editing_widget(self, widget):
        """Leave text editing and editable spin/combo boxes to Tk."""
        if widget is self.activity_log_text:
            return False
        return widget.winfo_class() in {
            "Entry", "TEntry", "Text", "Spinbox", "TSpinbox", "TCombobox",
        }

    def activate_scroll_target(self, target):
        """Select a pane for keyboard navigation without forcing OS focus."""
        if target is not None and target.winfo_exists():
            self.active_scroll_target = target
            target.focus_set()

    def select_scroll_target(self, event):
        """Clicking a pane selects it; never steal focus from an editor."""
        target = self.scroll_target_for_widget(event.widget)
        if target is not None:
            if self.is_scroll_editing_widget(event.widget):
                self.active_scroll_target = target
            else:
                self.activate_scroll_target(target)

    def handle_scroll_key(self, event):
        """Route unmodified navigation keys to the focused/active pane."""
        # Preserve modified key combinations used by text and accessibility tools.
        if event.state & (0x0001 | 0x0004 | 0x0008 | 0x0080 | 0x20000):
            return None
        if self.is_scroll_editing_widget(event.widget):
            return None
        target = self.scroll_target_for_widget(event.widget) or self.active_scroll_target
        if target is None or not target.winfo_exists():
            return None

        actions = {
            "Up": (-1, "units"), "Down": (1, "units"),
            "Prior": (-1, "pages"), "Next": (1, "pages"),
        }
        if event.keysym in actions:
            target.yview_scroll(*actions[event.keysym])
        elif event.keysym in {"Home", "End"}:
            target.yview_moveto(0 if event.keysym == "Home" else 1)
        else:
            return None
        return "break"

    def handle_scroll_wheel(self, event):
        """Route wheel input by pointer pane, not the keyboard's active pane."""
        target = self.scroll_target_for_widget(event.widget)
        if target is None or target is self.activity_log_text:
            # The log is a native Text widget with its own wheel bindings.
            return None
        widget = event.widget
        while widget is not None:
            if isinstance(widget, ctk.CTkScrollbar):
                # CTk versions may handle wheel input on their own scrollbar.
                return None
            widget = getattr(widget, "master", None)
        if getattr(event, "num", None) in (4, 5):
            steps = -3 if event.num == 4 else 3
        elif event.delta:
            steps = max(1, abs(event.delta) // 120) * (-3 if event.delta > 0 else 3)
        else:
            return None
        target.yview_scroll(steps, "units")
        return "break"

    def bind_scroll_navigation(self):
        """Bind once to this window, not globally to every Tk window."""
        self.root.bind("<Button-1>", self.select_scroll_target, add="+")
        # The native Text class may consume a click or navigation key before
        # the window binding runs. Give the read-only log a widget binding.
        self.activity_log_text.bind("<Button-1>", self.select_scroll_target, add="+")
        for key in ("Up", "Down", "Prior", "Next", "Home", "End"):
            self.root.bind(f"<{key}>", self.handle_scroll_key, add="+")
            self.activity_log_text.bind(f"<{key}>", self.handle_scroll_key, add="+")
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.root.bind(sequence, self.handle_scroll_wheel, add="+")

    def create_scrollable_content_panel(self, parent, *, activate=True):
        """Create a reliable scrollable content area."""
        outer_frame = ctk.CTkFrame(parent)
        outer_frame.grid_columnconfigure(0, weight=1)
        outer_frame.grid_rowconfigure(0, weight=1)

        colours = self.get_theme_colours()

        canvas = tk.Canvas(
            outer_frame,
            highlightthickness=0,
            borderwidth=0,
            background=colours["canvas_bg"],
            yscrollincrement=24,
            takefocus=True,
            **({} if activate else {"width": 200, "height": 200}),
        )
        canvas._dat_curator_theme_role = "canvas"
        canvas.grid(row=0, column=0, sticky="nsew")
        parent._scroll_target = canvas
        controls = self.create_scroll_controls(outer_frame, canvas)
        controls.grid(row=0, column=1, sticky="ns")

        # Keep both appearance colours at the native Tk/CTk boundary.
        # A transparent foreground makes descendants look through this
        # frame to the raw canvas, inheriting only its current colour.
        canvas_colours = ("#f2f2f2", "#2b2b2b")
        content_frame = ctk.CTkFrame(
            canvas, fg_color=canvas_colours, bg_color=canvas_colours,
            corner_radius=0,
        )
        content_frame._scroll_canvas = canvas
        content_window = canvas.create_window(
            (0, 0),
            window=content_frame,
            anchor="nw",
        )

        def update_scroll_region(_event=None):
            """Hide the entire control strip when the content fits."""
            if not canvas.winfo_exists():
                return
            canvas_height = canvas.winfo_height()
            canvas_width = canvas.winfo_width()
            content_height = content_frame.winfo_reqheight()

            if content_height <= canvas_height:
                canvas.configure(
                    scrollregion=(0, 0, canvas_width, canvas_height)
                )
                canvas.yview_moveto(0)
                controls.grid_remove()
            else:
                canvas.configure(
                    scrollregion=(0, 0, canvas_width, content_height)
                )
                controls.grid()

        def update_content_width(event):
            """Resize the content and refresh scrolling after layout."""
            canvas.itemconfigure(content_window, width=event.width)
            canvas.after_idle(update_scroll_region)

        content_frame.bind("<Configure>", update_scroll_region)
        canvas.bind("<Configure>", update_content_width)

        # Restore the default right-hand keyboard destination on page changes.
        if activate:
            self.activate_scroll_target(canvas)

            def focus_when_mapped(_event=None):
                if self.active_scroll_target is canvas:
                    self.activate_scroll_target(canvas)

            canvas.bind("<Map>", focus_when_mapped, add="+")
        return outer_frame, content_frame

    def create_selection_tree_preview(self, parent, start_row, tree):
        """Create a read-only preview of the normalised source selection tree."""
        preview_text = self.format_selection_tree_preview(tree)

        self.create_section(
            parent,
            start_row,
            "Selection preview",
            preview_text,
        )

    def format_selection_tree_preview(self, tree):
        """Format a selection tree as readable text."""
        lines = []

        for node in tree:
            self.format_selection_tree_node(node, lines, indent_level=0)

        return "\n".join(lines)

    def format_selection_tree_node(self, node, lines, indent_level):
        """Append one selection tree node to formatted output."""
        indent = "    " * indent_level

        if node["type"] == "category":
            state_label = self.format_category_state(node.get("state", "unchecked"))
            lines.append(f"{indent}{state_label} {node['label']}")

            for child in node.get("children", []):
                self.format_selection_tree_node(
                    child,
                    lines,
                    indent_level + 1,
                )

            return

        selected_label = "[x]" if node.get("selected") else "[ ]"
        lines.append(f"{indent}{selected_label} {node['label']}")

    def format_category_state(self, state):
        """Format category selection state."""
        if state == "checked":
            return "[x]"

        if state == "partial":
            return "[-]"

        return "[ ]"

    def create_selection_tree_widget(self, parent, start_row, tree):
        """Create an editable selection tree with read-only DAT information."""
        self.selection_statistics = load_selection_statistics(
            PROJECT_ROOT, self.selected_source_name, tree,
        )
        self.statistics_size_units = self.get_first_config_value(
            load_yaml(CONFIG_FILE), [("display", "size_units")],
        ) or "binary"
        title_label = ctk.CTkLabel(
            parent,
            text="Selection tree",
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        title_label.grid(
            row=start_row,
            column=0,
            columnspan=2,
            sticky="ew",
            padx=12,
            pady=(8, 3),
        )


        tree_frame = ctk.CTkFrame(
            parent,
            fg_color="transparent",
        )
        tree_frame.grid(
            row=start_row + 1,
            column=0,
            columnspan=2,
            sticky="ew",
            padx=12,
            pady=(0, 8),
        )
        tree_frame.grid_columnconfigure(0, weight=1)

        row_number = 0

        for node in tree:
            row_number = self.create_selection_tree_node(
                tree_frame,
                node,
                row_number,
                indent_level=0,
            )

        return start_row + 2

    def create_selection_tree_node(self, parent, node, row_number, indent_level, parent_node=None):
        """Create one row in the selection tree, with categories collapsed by default."""
        node["_parent"] = parent_node
        node["_parent_row"] = row_number

        row_frame = ctk.CTkFrame(parent, fg_color="transparent")
        row_frame.grid(
            row=row_number,
            column=0,
            sticky="ew",
            padx=(indent_level * 24, 8),
            pady=1,
        )
        row_frame.grid_columnconfigure(1, weight=1)

        if node["type"] == "category":
            node["_display_label"] = node["label"]

            if self.selected_source_name == "redump":
                redump_labels = {
                    "systems": "Systems",
                    "bios": "BIOS",
                }
                node["_display_label"] = redump_labels.get(
                    node["label"],
                    node["label"],
                )

            node["_expanded"] = False
            node["_children_rendered"] = False

            expand_button = ctk.CTkButton(
                row_frame,
                text="+",
                width=28,
                command=lambda: self.toggle_category_expanded(node),
            )
            expand_button.grid(row=0, column=0, sticky="w", padx=(4, 6), pady=2)

            state = node.get("state", "unchecked")
            selected = state in {"checked", "partial"}
            checkbox_var = ctk.BooleanVar(value=selected)

            checkbox = ctk.CTkCheckBox(
                row_frame,
                text=self.format_category_checkbox_text(node),
                variable=checkbox_var,
                state="normal",
                font=ctk.CTkFont(size=15),
                command=lambda: self.on_category_checkbox_changed(
                    node,
                    checkbox_var,
                ),
            )
            checkbox.grid(row=0, column=1, sticky="w", padx=4, pady=2)

            children_frame = ctk.CTkFrame(parent, fg_color="transparent")
            children_frame.grid_columnconfigure(0, weight=1)

            node["_expand_button"] = expand_button
            node["_children_frame"] = children_frame

            row_number += 2

        else:
            selected = bool(node.get("selected"))

            text_color = (
                ("gray10", "gray95")
                if selected
                else ("gray50", "gray55")
            )

            checkbox_var = ctk.BooleanVar(value=selected)

            checkbox = ctk.CTkCheckBox(
                row_frame,
                text=node["label"],
                variable=checkbox_var,
                state="normal",
                text_color=text_color,
                command=lambda: self.on_item_checkbox_changed(
                    node,
                    checkbox_var,
                ),
            )
            checkbox.grid(row=0, column=0, columnspan=2, sticky="w", padx=4, pady=2)

            labels = [node["label"]]
            ancestor = parent_node
            while ancestor is not None:
                labels.append(ancestor["label"])
                ancestor = ancestor.get("_parent")
            snapshot = self.selection_statistics.get(tuple(reversed(labels)))
            text, explanation = format_selection_statistics(snapshot, self.statistics_size_units)
            statistics_label = ctk.CTkLabel(
                row_frame, text=text, anchor="w", justify="left",
                font=ctk.CTkFont(size=12),
                text_color=("gray35", "gray70"),
                wraplength=650,
            )
            statistics_label.grid(row=1, column=0, columnspan=2,
                                  sticky="w", padx=(32, 4), pady=(0, 3))
            ToolTip(statistics_label, explanation)

            def wrap_statistics(event, label=statistics_label):
                width = max(100, event.width - 40)
                if label.cget("wraplength") != width:
                    label.configure(wraplength=width)

            row_frame.bind("<Configure>", wrap_statistics, add="+")

            row_number += 1

        node["_checkbox_var"] = checkbox_var
        node["_checkbox"] = checkbox

        return row_number

    def toggle_category_expanded(self, node):
        """Expand or collapse a category in the selection tree."""
        expanded = node.get("_expanded", False)
        children_frame = node.get("_children_frame")
        expand_button = node.get("_expand_button")

        if children_frame is None:
            return

        if expanded:
            children_frame.grid_remove()
            node["_expanded"] = False

            if expand_button is not None:
                expand_button.configure(text="+")

            return

        if not node.get("_children_rendered", False):
            self.render_category_children(node)

        children_frame.grid(
            row=node["_parent_row"] + 1,
            column=0,
            sticky="ew",
            padx=0,
            pady=0,
        )

        node["_expanded"] = True

        if expand_button is not None:
            expand_button.configure(text="-")

    def render_category_children(self, node):
        """Render child nodes for a category the first time it is expanded."""
        children_frame = node.get("_children_frame")

        if children_frame is None:
            return

        row_number = 0

        for child in node.get("children", []):
            row_number = self.create_selection_tree_node(
                children_frame,
                child,
                row_number,
                indent_level=1,
                parent_node=node,
            )

        node["_children_rendered"] = True

    def get_theme_colours(self):
        """Return appearance-aware colours for raw Tk widgets."""
        if ctk.get_appearance_mode() == "Dark":
            return {
                "canvas_bg": "#2b2b2b",
                "text_bg": "#2b2b2b",
                "text_fg": "#ffffff",
            }

        return {
            "canvas_bg": "#f2f2f2",
            "text_bg": "#f2f2f2",
            "text_fg": "#000000",
        }

    def section_background(self, parent):
        """Match a native paragraph to its enclosing CustomTkinter frame."""
        while isinstance(parent, ctk.CTkFrame):
            colour = parent.cget("fg_color")
            if colour != "transparent":
                if isinstance(colour, (tuple, list)):
                    return colour[ctk.get_appearance_mode() == "Dark"]
                if colour is not None:
                    return colour
            parent = parent.master
        return self.get_theme_colours()["text_bg"]

    def refresh_native_appearance(self):
        """Recolour only dat-curator's native Tk widgets after a theme change."""
        mode = ctk.get_appearance_mode()
        if mode != self.native_appearance_mode:
            colours = self.get_theme_colours()
            dark = mode == "Dark"
            styles = {
                "canvas": {"background": colours["canvas_bg"]},
                "text": {
                    "background": colours["text_bg"],
                    "foreground": colours["text_fg"],
                },
                "splitter": {"background": "#444444" if dark else "#d0d0d0"},
                "scroll_arrow": {
                    "background": colours["canvas_bg"],
                    "foreground": colours["text_fg"],
                    "highlightbackground": colours["canvas_bg"],
                    "highlightcolor": colours["canvas_bg"],
                    "activebackground": "#444444" if dark else "#dcdcdc",
                    "activeforeground": colours["text_fg"],
                },
            }
            pending = list(self.root.winfo_children())
            while pending:
                widget = pending.pop()
                role = getattr(widget, "_dat_curator_theme_role", None)
                if role == "message":
                    widget.configure(
                        background=self.section_background(widget.master),
                        foreground=colours["text_fg"],
                    )
                elif role in styles:
                    widget.configure(**styles[role])
                pending.extend(widget.winfo_children())

            self.native_appearance_mode = mode

        self.root.after(250, self.refresh_native_appearance)

    def update_run_state_for_selection_changes(self):
        """Synchronise source actions with unsaved selections."""
        if not self.selected_source_name:
            return

        status = next(
            (
                item for item in self.source_statuses
                if item.name == self.selected_source_name
            ),
            None,
        )

        if status is None:
            return

        dirty = (
            self.source_selection_dirty
            and self.dirty_source_name == self.selected_source_name
        )

        review_required = (
            str(status.status).lower() == "review required"
        )

        can_run = (
            status.enabled
            and not review_required
            and status.action_type not in (
                RECOVERY_REQUIRED, REVIEW_REASON_TERMS_ACCEPTANCE,
            )
            and not self.source_running
            and not dirty
        )

        if (
            self.run_source_button is not None
            and self.run_source_button.winfo_exists()
        ):
            self.run_source_button.configure(
                state="normal" if can_run else "disabled"
            )

        can_complete_review = (
            status.enabled
            and review_required
            and status.action_type not in (
                RECOVERY_REQUIRED, REVIEW_REASON_TERMS_ACCEPTANCE,
            )
            and not self.source_running
            and not dirty
        )

        if (
            self.review_complete_button is not None
            and self.review_complete_button.winfo_exists()
        ):
            self.review_complete_button.configure(
                state="normal" if can_complete_review else "disabled"
            )

        naming_checkbox = getattr(self, "folder_naming_checkbox", None)
        if naming_checkbox is not None and naming_checkbox.winfo_exists():
            naming_checkbox.configure(
                state="disabled" if dirty or self.source_running else "normal",
            )

        next_action = self.source_action_labels.get("next action")

        if next_action is not None and next_action.winfo_exists():
            if dirty and review_required and getattr(self, "initial_review_snapshot", None):
                message = (
                    "Save your source selections to complete the initial review."
                    if any(collect_leaf_states(self.current_selection_tree))
                    else "Save or discard changes, then confirm the saved selections."
                )
            elif dirty and review_required:
                message = (
                    "Save or discard your source selection changes "
                    "before completing review."
                )
            elif dirty:
                message = (
                    "Save or discard your platform selection changes "
                    "before running this source."
                )
            elif review_required and getattr(self, "initial_review_snapshot", None):
                message = "Choose DAT collections and save, or confirm your saved selections."
            else:
                message = (
                    GUI_RECOVERY_GUIDANCE
                    if status.action_type == RECOVERY_REQUIRED else status.next_action
                )
            next_action.configure(text=message)

    def mark_source_dirty(self, source_name):
        """Mark the current source selection tree as having unsaved changes."""
        self.source_selection_dirty = True
        self.dirty_source_name = source_name

        self.set_status(
            f"{source_name} has unsaved selection changes."
        )

        self.save_source_changes_button.configure(state="normal")
        self.discard_source_changes_button.configure(state="normal")
        self.update_run_state_for_selection_changes()
        self.update_run_all_button()

    def on_item_checkbox_changed(self, node, checkbox_var):
        """Handle a platform/item checkbox being toggled."""
        node["selected"] = checkbox_var.get()
        self.recalculate_parent_category_states(node)

        if self.selected_source_name:
            self.mark_source_dirty(self.selected_source_name)

    def discard_source_selection_changes(self):
        """Discard unsaved source changes and reload the source panel."""
        if not self.source_selection_dirty or not self.dirty_source_name:
            self.set_status("No source changes to discard.")
            return

        source_name = self.dirty_source_name
        self.logger.log(f"Discarding source changes for: {source_name}")

        self.source_selection_dirty = False
        self.dirty_source_name = None

        self.save_source_changes_button.configure(state="disabled")
        self.discard_source_changes_button.configure(state="disabled")

        for status in self.source_statuses:
            if status.name == source_name:
                self.show_source(
                    status,
                    force_refresh=True,
                )
                self.set_status(
                    f"Discarded source changes for {status.label}."
                )
                self.append_activity_log(
                    f"Discarded source changes for: {status.label}."
                )
                return

        self.set_status("Discarded source changes.")

    def set_running_controls_locked(self, locked):
        """Disable GUI controls during a source run and restore their states."""
        if locked:
            self.running_locked_controls = {}

            def lock_widget(widget):
                if isinstance(widget, (ctk.CTkButton, ctk.CTkCheckBox, ctk.CTkRadioButton)):
                    self.running_locked_controls[widget] = widget.cget("state")
                    widget.configure(state="disabled")

                for child in widget.winfo_children():
                    lock_widget(child)

            lock_widget(self.root)

        else:
            for widget, previous_state in self.running_locked_controls.items():
                if widget.winfo_exists():
                    widget.configure(state=previous_state)

            self.running_locked_controls = {}

    def update_source_action_buttons(self, status=None):
        """Update source action buttons based on current selection."""
        if status is None:
            self.enable_button.configure(state="disabled")
            self.disable_button.configure(state="disabled")
            return

        if status.enabled:
            self.enable_button.configure(state="disabled")
            self.disable_button.configure(state="normal")
        else:
            self.enable_button.configure(state="normal")
            self.disable_button.configure(state="disabled")

    def on_category_checkbox_changed(self, node, checkbox_var):
        """Handle a category checkbox being toggled."""
        current_state = node.get("state", "unchecked")

        selected = False if current_state == "checked" else True

        checkbox_var.set(selected)
        node["state"] = "checked" if selected else "unchecked"
        checkbox = node.get("_checkbox")

        if checkbox is not None:
            checkbox.configure(
                text=self.format_category_checkbox_text(node)
            )

        self.set_selection_tree_children(node, selected)
        self.recalculate_parent_category_states(node)

        if self.selected_source_name:
            self.mark_source_dirty(self.selected_source_name)

    def set_selection_tree_children(self, node, selected):
        """Set all descendant item checkboxes to the selected state."""
        for child in node.get("children", []):
            child_var = child.get("_checkbox_var")

            if child_var is not None:
                child_var.set(selected)

            if child["type"] == "item":
                child["selected"] = selected

            elif child["type"] == "category":
                child["state"] = "checked" if selected else "unchecked"
                self.set_selection_tree_children(child, selected)

    def recalculate_parent_category_states(self, node):
        """Recalculate category states from the changed node upwards."""
        parent_node = node.get("_parent")

        while parent_node is not None:
            new_state = self.calculate_gui_category_state(parent_node)
            parent_node["state"] = new_state

            checkbox_var = parent_node.get("_checkbox_var")
            checkbox = parent_node.get("_checkbox")

            if checkbox is not None:
                checkbox.configure(
                    text=self.format_category_checkbox_text(parent_node)
                )

            if checkbox_var is not None:
                checkbox_var.set(new_state in {"checked", "partial"})

            parent_node = parent_node.get("_parent")

    def calculate_gui_category_state(self, node):
        """Calculate checked, unchecked, or partial state for a GUI category node."""
        leaf_states = self.collect_gui_leaf_states(node)

        if not leaf_states:
            return "unchecked"

        if all(leaf_states):
            return "checked"

        if not any(leaf_states):
            return "unchecked"

        return "partial"

    def collect_gui_leaf_states(self, node):
        """Collect selected values from descendant item nodes."""
        states = []

        for child in node.get("children", []):
            if child["type"] == "item":
                states.append(bool(child.get("selected")))
            elif child["type"] == "category":
                states.extend(self.collect_gui_leaf_states(child))

        return states

    def format_category_checkbox_text(self, node):
        """Return display text for a category checkbox."""
        label = node.get("_display_label", node["label"])
        state = node.get("state", "unchecked")

        if state == "partial":
            return f"[partial] {label}"

        return label

    def on_window_close(self):
        """Handle GUI window close event."""
        if self.source_running:
            messagebox.showwarning(
                "Operation running",
                "A source, recovery or maintenance operation is currently processing.\n\n"
                "Please wait for it to finish before closing dat-curator.",
            )
            return

        if self.source_selection_dirty:
            source_name = self.dirty_source_name or "current source"

            self.logger.log(
                f"Unsaved selection changes detected for: {source_name}"
            )

            close_anyway = messagebox.askyesno(
                "Unsaved changes",
                (
                    f"You have unsaved selection changes for "
                    f"{source_name}.\n\n"
                    "Close dat-curator anyway?"
                ),
            )

            if not close_anyway:
                self.logger.log(
                    "User chose to remain in GUI and keep editing."
                )
                self.set_status(
                    f"Still editing unsaved changes for {source_name}."
                )
                return

            self.logger.log(
                "User chose to close GUI and discard unsaved selection changes."
            )

        self.logger.remove_listener(self.append_logger_message)
        self.root.destroy()

    def confirm_switch_away_from_dirty_source(self, target_label):
        """Confirm whether to save or discard source changes before switching."""
        source_name = self.dirty_source_name or "current source"

        self.logger.log(
            f"Unsaved selection changes detected before switching from: {source_name}"
        )

        choice = messagebox.askyesnocancel(
            "Unsaved changes",
            (
                f"You have unsaved selection changes for {source_name}.\n\n"
                f"Yes: save changes and switch to {target_label}\n"
                f"No: discard changes and switch to {target_label}\n"
                "Cancel: keep editing"
            ),
        )

        if choice is None:
            self.logger.log(
                f"User cancelled source switch and kept editing {source_name}."
            )
            self.set_status(f"Still editing unsaved changes for {source_name}.")
            return False

        if choice:
            saved = self.save_source_selection_changes(
                source_name=source_name,
                reload_source=False,
            )

            if not saved:
                return False

            self.logger.log(
                f"User saved unsaved changes for {source_name} and switched source."
            )
            return True

        self.logger.log(
            f"User discarded unsaved changes for {source_name} and switched source."
        )
        self.source_selection_dirty = False
        self.dirty_source_name = None
        self.save_source_changes_button.configure(state="disabled")
        self.discard_source_changes_button.configure(state="disabled")
        return True

    def save_source_selection_changes(self, source_name=None, reload_source=True):
        """Save source selection changes back to YAML."""
        if not self.ensure_configuration_ready():
            return False
        if not self.source_selection_dirty:
            self.set_status("No source selection changes to save.")
            return False

        source_name = source_name or self.dirty_source_name or self.selected_source_name

        status = next(
            (item for item in self.source_statuses if item.name == source_name), None,
        )
        snapshot = (
            getattr(self, "initial_review_snapshot", None)
            if status is not None and source_name == self.selected_source_name
            else None
        )
        # The gate was identified when the source panel was rendered. A later
        # replacement must not be mistaken for the review the user saw.
        auto_complete = snapshot is not None and any(
            collect_leaf_states(self.current_selection_tree)
        )
        try:
            success = save_source_selection_tree(
                source_name,
                self.current_selection_tree,
            )
        except Exception as error:
            self.logger.log(f"Failed to save source selection changes: {error}")
            success = False

        if not success:
            self.logger.log(
                f"Failed to save source selection changes for: {source_name}"
            )
            self.set_status(
                f"Failed to save source selection changes for {source_name}."
            )
            return False

        self.logger.log(f"Saved source selection changes for: {source_name}")
        self.append_activity_log(f"Saved source changes for: {source_name}.")

        self.source_selection_dirty = False
        self.dirty_source_name = None
        review_completed = False
        if auto_complete:
            try:
                review_completed = complete_initial_selection_review(
                    SOURCES_DIR, source_name, status.action_target, snapshot,
                )
            except OSError as error:
                self.logger.log(f"Unable to remove initial review gate: {error}")
            if review_completed:
                self.logger.log(f"Initial collection review completed for: {source_name}")
                self.append_activity_log(f"Initial collection review completed for: {status.label}.")
            else:
                self.append_activity_log(
                    "Selections saved, but initial review completion could not be verified."
                )
                messagebox.showwarning(
                    "Initial review not completed",
                    "Selections were saved, but the review gate could not be safely completed. "
                    "Check the current review before running this source.",
                    parent=self.root,
                )

        self.update_run_all_button()
        self.save_source_changes_button.configure(state="disabled")
        self.discard_source_changes_button.configure(state="disabled")

        if auto_complete:
            self.refresh_statuses()
        elif reload_source:
            for status in self.source_statuses:
                if status.name == source_name:
                    self.show_source(status, force_refresh=True)
                    break

        if review_completed:
            self.set_status(f"Saved selections and completed initial review for {source_name}.")
        elif auto_complete:
            self.set_status(f"Saved selections for {source_name}; check outstanding review.")
        else:
            self.set_status(f"Saved source selection changes for {source_name}.")
        return True

    def append_logger_message(self, message):
        """Queue backend logger messages for display on the GUI thread."""
        self.logger_queue.put(message)

    def process_logger_queue(self):
        """Display queued logger messages on the GUI thread."""
        try:
            while True:
                message = self.logger_queue.get_nowait()
                self.append_activity_log(message)

        except queue.Empty:
            pass

        self.root.after(100, self.process_logger_queue)

    def append_activity_log(self, message):
        """Append a timestamped message to the GUI activity log."""
        timestamp = datetime.now().strftime("%H:%M:%S")

        follow_end = self.activity_log_text.yview()[1] >= 1.0
        self.activity_log_text.configure(state="normal")
        self.activity_log_text.insert("end", f"[{timestamp}] {message}\n")
        if follow_end:
            self.activity_log_text.see("end")
        self.activity_log_text.configure(state="disabled")

    def load_review_gate_notes(self):
        """Load generic GUI review-gate wording."""
        gui_notes = self.load_gui_notes()

        return self.get_first_config_value(
            gui_notes,
            [("review_gates", "generic")],
        ) or {}

    def create_last_run_failure_panel(self, parent, row_number, status):
        """Create a GUI-facing panel describing the last failed source run."""
        outcome = status.last_outcome.replace("_", " ").title()

        lines = [
            f"Result: {outcome}",
        ]

        if status.last_message:
            lines.extend([
                "",
                status.last_message,
            ])

        if status.last_details:
            lines.append("")
            lines.append("Details:")

            for detail in status.last_details:
                lines.append(f"- {detail}")

        if (
            status.last_outcome == "deployment_failure"
            and "Owned DAT removal requires safety.allow_datroot_cleanup."
            in (status.last_details or [])
        ):
            lines.extend([
                "",
                "If you want to allow these removals, enable Settings > Safety > "
                "Allow removal of obsolete owned DATs, then save settings "
                "and run the source again. This is independent of archive retention.",
            ])

        if status.last_recorded_at:
            lines.extend([
                "",
                f"Recorded: {status.last_recorded_at}",
            ])

        self.create_section(
            parent,
            row_number,
            "Last run failed",
            "\n".join(lines),
        )

        return row_number + 2


    @staticmethod
    def format_grouped_review_changes(changes, heading):
        """Format category-grouped review changes for the GUI."""
        if not isinstance(changes, dict):
            return []

        review_lines = []
        total = 0

        for category, value in changes.items():
            if isinstance(value, dict):
                groups = [
                    (f"{category} / {subcategory}", entries)
                    for subcategory, entries in value.items()
                ]
            else:
                groups = [(category, value)]

            for group_name, entries in groups:
                if not isinstance(entries, list) or not entries:
                    continue

                total += len(entries)

                review_lines.append("")
                review_lines.append(
                    f"  {group_name} ({len(entries)}):"
                )

                for entry in entries:
                    review_lines.append(f"    - {entry}")

        if not total:
            return [f"{heading}: None"]

        return [
            f"{heading}: {total}",
            *review_lines,
        ]


    def load_source_review_changes(self, status):
        """Load structured review-gate changes for the selected source."""
        if not status.action_target:
            return {}

        changes_path = Path(status.action_target)

        if not changes_path.exists():
            return {}

        try:
            gate = load_yaml(changes_path)
        except Exception:
            return {}

        if not isinstance(gate, dict):
            return {}

        return gate

    def create_hbmame_initial_review(self, parent, row_number, strip_versions):
        """Expose the folder naming policy before HBMAME inventory generation."""
        self.create_section(
            parent, row_number, "Initial HBMAME setup",
            "Choose how non-update DAT folders should be named. No HBMAME "
            "inventory has been generated yet, so there are no collections to select.\n\n"
            "The setting is saved immediately. Mark review complete, then "
            "run HBMAME again to discover the available DAT collections.",
        )
        variable = ctk.BooleanVar(value=strip_versions)
        frame = ctk.CTkFrame(parent)
        frame.grid(row=row_number + 2, column=0, columnspan=2, sticky="ew", padx=12, pady=(4, 8))
        frame.grid_columnconfigure(0, weight=1)
        ctk.CTkCheckBox(
            frame, text="Strip versions from non-update folder names",
            variable=variable,
            command=lambda: self.on_hbmame_initial_option_changed(variable),
        ).grid(row=0, column=0, sticky="w", padx=12, pady=(12, 6))
        self.create_section(
            frame, 1, "Folder naming",
            "Enabled: HBMAME ROMs (merged)\n"
            "Disabled: HBMAME 0.245.32 ROMs (merged)\n\n"
            "Update sets always retain their version ranges. "
            "This preference is applied when the initial folder mappings are generated.",
            columnspan=1,
        )
        return row_number + 3

    def on_hbmame_initial_option_changed(self, variable):
        """Persist the first-stage preference; keep the gate in place."""
        if not self.ensure_configuration_ready():
            return
        value = variable.get()
        try:
            save_hbmame_initial_option(SOURCES_DIR / "hbmame.yaml", value)
        except Exception as error:
            variable.set(not value)
            self.logger.log(f"Failed to save HBMAME setting: {error}")
            self.set_status("Failed to save HBMAME setting.")
            messagebox.showerror("HBMAME configuration", str(error), parent=self.root)
            return
        self.logger.log(f"Saved HBMAME folder naming preference: strip versions = {value}.")
        self.append_activity_log(f"Saved HBMAME folder naming preference: strip versions = {value}.")
        self.set_status("HBMAME folder naming preference saved.")

    def get_initial_selection_review(self, status):
        """Return the identifiable initial collection review shown to the user."""
        if str(status.status).lower() != "review required":
            return None
        return initial_selection_review_snapshot(
            SOURCES_DIR, status.name, getattr(status, "action_target", None),
        )

    def create_review_gate_panel(self, parent, row_number, status):
        """Create a GUI-facing review gate panel."""
        if status.name == "mame" and status.action_target:
            try:
                header = Path(status.action_target).read_text(encoding="utf-8").splitlines()[0]
            except (OSError, UnicodeError, IndexError):
                header = ""
            if header == "# dat-curator MAME setup gate":
                self.create_section(
                    parent, row_number, "Initial MAME setup",
                    "Choose the folder naming preference below, then mark review complete. "
                    "The next run discovers the DAT collections and downloads the EXTRAs DAT "
                    "ZIP for inspection, without deploying any DATs.",
                )
                return row_number + 2
            if header == "# dat-curator MAME Update set review gate":
                self.create_section(
                    parent, row_number, "Update set choices require review",
                    "Review the Update sets in the selection tree. Standard and dir2dat "
                    "variants are independent, and new families start unselected. "
                    "Save your choices, then mark review complete before running MAME.",
                )
                return row_number + 2

        if status.name == "hbmame":
            strip_versions = read_hbmame_initial_option(SOURCES_DIR / "hbmame.yaml")
            if strip_versions is not None:
                return self.create_hbmame_initial_review(parent, row_number, strip_versions)

        if self.get_initial_selection_review(status) is not None:
            self.create_section(
                parent, row_number, "Initial collection selection",
                "Choose your wanted DAT collections below and save source changes. "
                "Saving a non-empty selection completes this initial review.\n\n"
                "If your choices are already saved, or you intentionally want no "
                "collections selected, use Mark review complete to confirm them. "
                "No acquisition or deployment starts automatically.",
            )
            return row_number + 2

        notes = self.load_review_gate_notes()

        title = notes.get("title", "Review required")
        summary = notes.get(
            "summary",
            (
                "This source needs your attention before it can continue.\n\n"
                "Review the changes shown below, save any required changes, "
                "then mark the review as complete."
            ),
        )
        warning = notes.get(
            "warning",
            "The source will not run while review is required.",
        )

        lines = [
            summary.strip(),
            "",
            warning.strip(),
        ]

        gate = {}
        changes = {}

        if status.name == "nointro":
            gate = self.load_source_review_changes(status)

            if gate:
                previous_pack = gate.get(
                    "previous_love_pack", "Unknown"
                )
                current_pack = gate.get(
                    "current_love_pack", "Unknown"
                )

                previous_count = gate.get(
                    "previous_dat_count", "Unknown"
                )
                current_count = gate.get(
                    "current_dat_count", "Unknown"
                )

                lines.extend(["", "No-Intro inventory comparison:"])
                if (
                    previous_pack == current_pack
                    and previous_pack not in (None, "", "Unknown", "none")
                ):
                    lines.append(f"  Love Pack used for both inventories: {current_pack}")
                else:
                    lines.extend([
                        f"  Previous Love Pack: {previous_pack}",
                        f"  Current Love Pack: {current_pack}",
                    ])
                lines.extend([
                    "  Combined DATs (Love Pack and supplemental DATs):",
                    f"    Previous: {previous_count}    Current: {current_count}",
                    "",
                    "Detected changes:",
                    "",
                ])

                added_lines = self.format_grouped_review_changes(
                    gate.get("added_platforms"),
                    "Added platforms",
                )

                removed_lines = self.format_grouped_review_changes(
                    gate.get("removed_platforms"),
                    "Removed platforms",
                )

                lines.extend(added_lines)
                lines.append("")
                lines.extend(removed_lines)

            else:
                lines.extend([
                    "",
                    "Unable to load the No-Intro review details.",
                    "Check nointro_changes.yaml before completing review.",
                ])

        if status.name == "redump":
            gate = self.load_source_review_changes(status)
            changes = gate.get("changes", {}) if isinstance(gate, dict) else {}

            review_lines = []

            for group_name, display_name in (
                ("systems", "Systems"),
                ("bios", "BIOS"),
            ):
                group_changes = changes.get(group_name, {}) or {}

                removed = group_changes.get("removed", []) or []
                availability_changed = (
                    group_changes.get("availability_changed", []) or []
                )
                download_types_changed = (
                    group_changes.get("download_types_changed", []) or []
                )

                if not (
                    removed
                    or availability_changed
                    or download_types_changed
                ):
                    continue

                review_lines.append("")
                review_lines.append(display_name)

                if removed:
                    review_lines.append(f"  Removed ({len(removed)}):")
                    for entry in removed:
                        review_lines.append(f"    - {entry}")

                if availability_changed:
                    review_lines.append(
                        f"  Availability changed ({len(availability_changed)}):"
                    )

                    for item in availability_changed:
                        entry = item.get("entry", "Unknown entry")
                        old_value = item.get("from", "unknown")
                        new_value = item.get("to", "unknown")

                        review_lines.append(
                            f"    {entry}: {old_value} -> {new_value}"
                        )

                if download_types_changed:
                    review_lines.append(
                        f"  Download types changed ({len(download_types_changed)}):"
                    )

                    for item in download_types_changed:
                        entry = item.get("entry", "Unknown entry")
                        review_lines.append(f"    {entry}")

                        for field, label in (
                            ("supported_added", "Supported added"),
                            ("supported_removed", "Supported removed"),
                            ("unsupported_added", "Unsupported added"),
                            ("unsupported_removed", "Unsupported removed"),
                        ):
                            values = item.get(field, []) or []

                            for value in values:
                                review_lines.append(
                                    f"      {label}: {value}"
                                )

            if review_lines:
                lines.append("")
                lines.append("Detected changes:")
                lines.extend(review_lines)

        self.create_section(
            parent,
            row_number,
            title,
            "\n".join(lines),
        )

        row_number += 2

        if status.name == "nointro":
            self.nointro_review_addition_vars = {}

            additions = gate.get("added_platforms") or {}

            if not isinstance(additions, dict):
                return row_number

            grouped_additions = []

            for category, value in additions.items():
                if isinstance(value, dict):
                    for subcategory, entries in value.items():
                        if isinstance(entries, list):
                            grouped_additions.append(
                                (category, subcategory, entries)
                            )
                elif isinstance(value, list):
                    grouped_additions.append(
                        (category, None, value)
                    )

            if not any(entries for _, _, entries in grouped_additions):
                return row_number

            heading = ctk.CTkLabel(
                parent,
                text="New No-Intro platforms",
                font=ctk.CTkFont(weight="bold"),
                anchor="w",
            )
            heading.grid(
                row=row_number,
                column=0,
                columnspan=2,
                sticky="ew",
                padx=12,
                pady=(18, 4),
            )
            row_number += 1

            guidance = ctk.CTkLabel(
                parent,
                text=(
                    "Select new platforms to add to Download. "
                    "Unselected platforms will be added to Skip."
                ),
                anchor="w",
                justify="left",
                wraplength=700,
            )
            guidance.grid(
                row=row_number,
                column=0,
                columnspan=2,
                sticky="ew",
                padx=12,
                pady=(0, 8),
            )
            row_number += 1

            for category, subcategory, entries in grouped_additions:
                if not entries:
                    continue

                group_name = (
                    f"{category} / {subcategory}"
                    if subcategory else category
                )

                group_label = ctk.CTkLabel(
                    parent,
                    text=f"{group_name} ({len(entries)})",
                    font=ctk.CTkFont(weight="bold"),
                    anchor="w",
                )
                group_label.grid(
                    row=row_number,
                    column=0,
                    columnspan=2,
                    sticky="ew",
                    padx=12,
                    pady=(8, 4),
                )
                row_number += 1

                for entry in entries:
                    selected_var = ctk.BooleanVar(value=False)

                    checkbox = ctk.CTkCheckBox(
                        parent,
                        text=entry,
                        variable=selected_var,
                    )
                    checkbox.grid(
                        row=row_number,
                        column=0,
                        columnspan=2,
                        sticky="w",
                        padx=(28, 12),
                        pady=2,
                    )

                    key = (category, subcategory or "", entry)
                    self.nointro_review_addition_vars[key] = selected_var

                    row_number += 1

            return row_number

        if status.name != "redump":
            return row_number

        self.redump_review_addition_vars = {}

        additions_present = any(
            (changes.get(group_name, {}) or {}).get("added", [])
            for group_name in ("systems", "bios")
        )

        if not additions_present:
            return row_number

        additions_title = ctk.CTkLabel(
            parent,
            text="New Redump entries",
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        additions_title.grid(
            row=row_number,
            column=0,
            columnspan=2,
            sticky="ew",
            padx=12,
            pady=(18, 4),
        )

        row_number += 1

        guidance = ctk.CTkLabel(
            parent,
            text=(
                "Select any new entries you want to download. "
                "Unselected entries will be added to Skip when the review is completed."
            ),
            anchor="w",
            justify="left",
            wraplength=700,
        )
        guidance.grid(
            row=row_number,
            column=0,
            columnspan=2,
            sticky="ew",
            padx=12,
            pady=(0, 8),
        )

        row_number += 1

        for group_name, display_name in (
            ("systems", "Systems"),
            ("bios", "BIOS"),
        ):
            added = (
                (changes.get(group_name, {}) or {}).get("added", []) or []
            )

            if not added:
                continue

            group_label = ctk.CTkLabel(
                parent,
                text=f"{display_name} ({len(added)})",
                font=ctk.CTkFont(weight="bold"),
                anchor="w",
            )
            group_label.grid(
                row=row_number,
                column=0,
                columnspan=2,
                sticky="ew",
                padx=12,
                pady=(8, 4),
            )

            row_number += 1

            self.redump_review_addition_vars[group_name] = {}

            for entry in added:
                selected_var = ctk.BooleanVar(value=False)

                checkbox = ctk.CTkCheckBox(
                    parent,
                    text=entry,
                    variable=selected_var,
                )
                checkbox.grid(
                    row=row_number,
                    column=0,
                    columnspan=2,
                    sticky="w",
                    padx=(28, 12),
                    pady=2,
                )

                self.redump_review_addition_vars[group_name][entry] = selected_var

                row_number += 1

        return row_number


    def get_selected_redump_review_additions(self):
        """Return new Redump review entries selected for download."""
        selected_additions = {
            "systems": [],
            "bios": [],
        }

        for group_name, entries in self.redump_review_addition_vars.items():
            for entry, selected_var in entries.items():
                if selected_var.get():
                    selected_additions.setdefault(group_name, []).append(entry)

        return selected_additions


    def get_selection_summary(self, tree):
        """Return selected/available group and entry counts for a selection tree."""
        total_groups = 0
        selected_groups = 0
        total_entries = 0
        selected_entries = 0

        def count_entries(node):
            nonlocal total_entries, selected_entries

            if node["type"] == "item":
                total_entries += 1

                if node.get("selected"):
                    selected_entries += 1

                return bool(node.get("selected"))

            group_has_selected_entry = False

            for child in node.get("children", []):
                if count_entries(child):
                    group_has_selected_entry = True

            return group_has_selected_entry

        for node in tree:
            if node["type"] == "category":
                total_groups += 1

                if count_entries(node):
                    selected_groups += 1

            elif node["type"] == "item":
                total_entries += 1

                if node.get("selected"):
                    selected_entries += 1

        return {
            "selected_groups": selected_groups,
            "total_groups": total_groups,
            "selected_entries": selected_entries,
            "total_entries": total_entries,
        }

    def create_source_action_card(
        self,
        parent,
        row_number,
        status,
        selection_tree,
    ):
        """Display a compact, two-row source status summary."""
        card = ctk.CTkFrame(parent)
        card.grid(
            row=row_number,
            column=0,
            columnspan=2,
            sticky="ew",
            padx=12,
            pady=(6, 5),
        )
        card.grid_columnconfigure(3, weight=1)

        selection_summary = self.get_selection_summary(selection_tree)
        last_run = (
            status.last_outcome.replace("_", " ").title()
            if status.last_outcome
            else "Not yet run"
        )

        # Four compact items on one row. The status value remains accessible
        # so run_selected_source_placeholder() can display "Running...".
        items = (
            ("Status:", status.status, "status"),
            ("Last run:", last_run, "last run"),
            (
                "Groups:",
                f"{selection_summary['selected_groups']} of "
                f"{selection_summary['total_groups']}",
                "groups",
            ),
            (
                "Entries:",
                f"{selection_summary['selected_entries']} of "
                f"{selection_summary['total_entries']}",
                "entries",
            ),
        )

        self.source_action_labels = {}

        for column, (label_text, value_text, key) in enumerate(items):
            item = ctk.CTkFrame(card, fg_color="transparent")
            item.grid(
                row=0,
                column=column,
                sticky="w",
                padx=(12 if column == 0 else 8, 8),
                pady=(10, 4),
            )
            # Keep each label with its value, even on narrower windows.
            label = ctk.CTkLabel(
                item,
                text=label_text,
                font=ctk.CTkFont(weight="bold"),
                anchor="w",
            )
            label.grid(row=0, column=0, sticky="w", padx=(0, 5))

            value = ctk.CTkLabel(item, text=value_text, anchor="w")
            value.grid(row=0, column=1, sticky="w")
            self.source_action_labels[key] = value

        next_action = ctk.CTkFrame(card, fg_color="transparent")
        next_action.grid(
            row=1,
            column=0,
            columnspan=4,
            sticky="ew",
            padx=12,
            pady=(0, 6),
        )
        next_action.grid_columnconfigure(1, weight=1)

        label = ctk.CTkLabel(
            next_action,
            text="Next action:",
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        label.grid(row=0, column=0, sticky="nw", padx=(0, 8))

        value = ctk.CTkLabel(
            next_action,
            text=(
                GUI_RECOVERY_GUIDANCE
                if status.action_type == RECOVERY_REQUIRED else status.next_action
            ),
            anchor="w",
            justify="left",
            wraplength=650,
        )
        value.grid(row=0, column=1, sticky="ew")
        self.source_action_labels["next action"] = value


    def run_source_worker(self, source_name):
        """Execute a source in a background thread."""
        try:
            from .core import run_source_command

            result = run_source_command(source_name, self.logger)

            self.source_result_queue.put(
                ("completed", result)
            )

        except Exception as error:
            self.source_result_queue.put(
                ("failed", error)
            )


    def handle_nointro_terms_result(self, status, payload):
        """Process Terms operations on the GUI thread."""
        if status == "terms_review_ready":
            try:
                opened = webbrowser.open(DATOMATIC_TERMS_URL)
            except Exception:
                opened = False

            if not opened:
                messagebox.showinfo(
                    "DAT-o-MATIC Terms",
                    (
                        "Open this address in your browser "
                        "to review the Terms:\n\n"
                        f"{DATOMATIC_TERMS_URL}"
                    ),
                    parent=self.root,
                )

            acknowledged = messagebox.askyesno(
                "DAT-o-MATIC Terms review",
                (
                    "Please review the DAT-o-MATIC Terms "
                    "in your browser.\n\n"
                    "Have you reviewed the current Terms "
                    "and Conditions?\n\n"
                    "Select Yes only after reviewing them."
                ),
                parent=self.root,
            )

            if acknowledged:
                self.nointro_reviewed_fingerprint = payload
                self.set_status(
                    "DAT-o-MATIC Terms review acknowledged."
                )
                self.append_activity_log(
                    "DAT-o-MATIC Terms review acknowledged."
                )
            else:
                self.nointro_reviewed_fingerprint = None
                self.set_status(
                    "DAT-o-MATIC Terms review not acknowledged."
                )
                self.append_activity_log(
                    "DAT-o-MATIC Terms review not acknowledged."
                )

        elif status == "terms_review_failed":
            message = f"Could not retrieve DAT-o-MATIC Terms: {payload}"
            self.logger.log(message)
            self.set_status("DAT-o-MATIC Terms review failed.")

            messagebox.showerror(
                "DAT-o-MATIC Terms",
                message,
                parent=self.root,
            )

        elif status == "terms_completed":
            self.nointro_reviewed_fingerprint = None

            message = (
                "DAT-o-MATIC Terms accepted and "
                "Downloads access verified."
            )

            self.logger.log(message)
            self.append_activity_log(message)
            self.set_status(message)

            messagebox.showinfo(
                "DAT-o-MATIC Terms",
                (
                    "Terms acceptance completed successfully.\n\n"
                    "You may now run No-Intro."
                ),
                parent=self.root,
            )

        elif status == "terms_failed":
            message = f"DAT-o-MATIC Terms acceptance failed: {payload}"

            self.logger.log(message)
            self.append_activity_log(message)

            if isinstance(payload, TermsReviewRequired):
                self.nointro_reviewed_fingerprint = None

                self.set_status(
                    "Review the current DAT-o-MATIC Terms first."
                )

                messagebox.showwarning(
                    "DAT-o-MATIC Terms review required",
                    (
                        f"{payload}\n\n"
                        "Select Review Terms before "
                        "attempting acceptance again."
                    ),
                    parent=self.root,
                )
            else:
                self.set_status(
                    "DAT-o-MATIC Terms acceptance failed."
                )

                messagebox.showerror(
                    "DAT-o-MATIC Terms",
                    message,
                    parent=self.root,
                )


    def process_source_result_queue(self):
        """Handle completed source operations on the GUI thread."""
        try:
            status, payload = self.source_result_queue.get_nowait()

        except queue.Empty:
            self.root.after(100, self.process_source_result_queue)
            return

        if status == "recovery_confirmation":
            self.handle_recovery_confirmation(payload)
            self.root.after(100, self.process_source_result_queue)
            return

        self.source_running = False
        self.source_worker = None
        self.set_running_controls_locked(False)

        if status in ("maintenance_inspected", "maintenance_finished", "maintenance_stopped"):
            if not self.ensure_configuration_ready():
                self.root.after(100, self.process_source_result_queue)
                return
            report, _ = payload
            if self.current_page == "settings" and self.maintenance_report.winfo_exists():
                self.maintenance_report.configure(text=report)
            self.update_run_all_button()
            self.set_status({
                "maintenance_inspected": "Transaction storage inspection complete.",
                "maintenance_finished": "Transaction maintenance complete.",
                "maintenance_stopped": "Transaction maintenance stopped or cancelled.",
            }[status])
            self.root.after(100, self.process_source_result_queue)
            return

        if status in ("recovery_inspected", "recovery_finished", "recovery_stopped"):
            report, target = payload
            self.refresh_statuses()
            if self.configuration_required:
                self.root.after(100, self.process_source_result_queue)
                return
            self.show_recovery_panel(report, target)
            self.set_status({
                "recovery_inspected": "Recovery inspection complete.",
                "recovery_finished": "Recovery completed.",
                "recovery_stopped": "Recovery stopped or cancelled.",
            }[status])
            self.root.after(100, self.process_source_result_queue)
            return

        if status in (
            "terms_review_ready",
            "terms_review_failed",
            "terms_completed",
            "terms_failed",
        ):
            if not self.ensure_configuration_ready():
                self.root.after(100, self.process_source_result_queue)
                return
            if status == "terms_completed":
                self.refresh_statuses()

            self.handle_nointro_terms_result(status, payload)

            if (
                status != "terms_completed"
                and self.selected_source_name == "nointro"
            ):
                self.update_nointro_terms_controls()

            self.root.after(
                100,
                self.process_source_result_queue,
            )
            return

        source_label = self.running_source_label

        if status == "completed":
            from .result import log_source_result

            log_source_result(self.logger, payload)

            self.append_activity_log(
                f"Source finished: {source_label} - {payload.outcome}."
            )

            if (
                payload.source_name == "nointro"
                and payload.outcome == "review_required"
                and payload.message.startswith(
                    "Multiple No-Intro Love Packs share the latest date"
                )
            ):
                messagebox.showwarning(
                    "No-Intro — Love Pack selection",
                    payload.message,
                    parent=self.root,
                )

            self.set_status(
                f"{source_label} finished: {payload.outcome}."
            )

            if (
                payload.source_name == "nointro"
                and payload.outcome == "review_required"
                and payload.review_reason == REVIEW_REASON_TERMS_ACCEPTANCE
            ):
                messagebox.showwarning(
                    "No-Intro — DAT-o-MATIC Terms required",
                    (
                        "DAT-o-MATIC is requesting acceptance of its "
                        "Terms and Conditions.\n\n"
                        "No-Intro processing has stopped safely.\n\n"
                        "Select No-Intro, review the current Terms "
                        "and explicitly accept them using the controls "
                        "provided.\n\n"
                        "Once acceptance has been verified, "
                        "run No-Intro again."
                    ),
                    parent=self.root,
                )

        else:
            self.logger.log(
                f"GUI source run failed for {source_label}: {payload}"
            )

            self.append_activity_log(
                f"Source failed: {source_label} - {payload}."
            )

            self.set_status(f"{source_label} failed.")

        self.refresh_statuses()
        self.root.after(100, self.process_source_result_queue)

    def run_selected_source_placeholder(self):
        """Start the selected source in a background worker thread."""
        if not self.ensure_configuration_ready():
            return
        if not self.selected_source_name:
            self.set_status("No source selected.")
            return

        if self.source_running:
            self.set_status("A source is already running.")
            return

        if self.source_selection_dirty:
            self.set_status("Save or discard source changes before running.")
            self.append_activity_log(
                "Run source blocked because there are unsaved source changes."
            )
            return

        recovery_blockers = get_recovery_blockers()
        if recovery_blockers:
            self.refresh_statuses()
            self.set_status("Deployment recovery required.")
            messagebox.showwarning(
                "Deployment recovery required",
                "\n".join(recovery_blockers) + "\n\n" + GUI_RECOVERY_GUIDANCE,
                parent=self.root,
            )
            return

        source_name = self.selected_source_name
        source_label = self.selected_source_label

        self.source_running = True
        self.running_source_label = source_label

        if self.run_source_button is not None:
            self.run_source_button.configure(state="disabled")

        status_label = self.source_action_labels.get("status")

        if status_label is not None and status_label.winfo_exists():
            status_label.configure(text="Running...")

        self.set_status(f"Running {source_label}...")
        self.append_activity_log(f"Running source: {source_label}.")

        self.source_worker = threading.Thread(
            target=self.run_source_worker,
            args=(source_name,),
            daemon=False,
        )

        self.set_running_controls_locked(True)
        self.source_worker.start()

    def review_source_changes_placeholder(self):
        """Mark the selected source review gate as complete."""
        if not self.ensure_configuration_ready():
            return
        if not self.selected_source_name:
            self.set_status("No source selected.")
            return

        if (
            self.source_selection_dirty
            and self.dirty_source_name == self.selected_source_name
        ):
            self.set_status("Save or discard source changes before completing review.")
            self.append_activity_log(
                "Review completion blocked because there are unsaved source changes."
            )
            return

        status = None

        for item in self.source_statuses:
            if item.name == self.selected_source_name:
                status = item
                break

        if status is None:
            self.set_status("Selected source status could not be found.")
            return

        if str(status.status).lower() != "review required":
            self.set_status(f"{status.label} does not currently require review.")
            return

        changes_path = Path(status.action_target) if status.action_target else None

        if changes_path is None:
            self.set_status(f"No review gate file is recorded for {status.label}.")
            return

        initial_snapshot = self.get_initial_selection_review(status)
        displayed_snapshot = getattr(self, "initial_review_snapshot", None)
        if displayed_snapshot is not None and initial_snapshot != displayed_snapshot:
            self.set_status("Initial review changed; refresh before completing it.")
            self.append_activity_log("Initial review was not completed because it changed.")
            return
        confirmation = "Only continue if you have reviewed the changes shown in this panel."
        if status.name == "hbmame":
            initial_option = read_hbmame_initial_option(SOURCES_DIR / "hbmame.yaml")
            if initial_option is not None:
                policy = "Strip versions" if initial_option else "Keep versions"
                confirmation = (
                    f"Folder naming for non-update DATs: {policy}.\n\n"
                    "The next run will generate the inventory for collection selection. "
                    "No DATs will be deployed by completing this review."
                )

        if initial_snapshot is not None:
            confirmation = (
                "Complete the initial collection review using the currently saved "
                "selections? No acquisition or deployment will start automatically."
            )

        confirm = messagebox.askyesno(
            "Mark review complete",
            f"Mark review complete for {status.label}?\n\n" + confirmation,
        )

        if not confirm:
            self.set_status(f"Review completion cancelled for {status.label}.")
            return

        try:
            if initial_snapshot is not None:
                if not complete_initial_selection_review(
                    SOURCES_DIR, status.name, changes_path, initial_snapshot,
                ):
                    self.set_status("Initial review changed; refresh before completing it.")
                    self.append_activity_log("Initial review was not completed because it changed.")
                    return
                self.logger.log(f"Initial collection review completed for: {status.name}")
                self.append_activity_log(f"Initial collection review completed for: {status.label}.")

            elif status.name == "redump":
                redump_yaml = SOURCES_DIR / "redump.yaml"

                selected_additions = self.get_selected_redump_review_additions()

                completed = complete_redump_review(
                    project_root=SOURCES_DIR.parents[1],
                    redump_yaml=redump_yaml,
                    redump_changes=changes_path,
                    selected_additions=selected_additions,
                )

                if not completed:
                    self.logger.log(
                        "Redump review could not be completed automatically."
                    )
                    self.append_activity_log(
                        "Redump review remains open because it contains "
                        "changes that require manual handling."
                    )
                    self.set_status(
                        "Redump review could not be completed automatically."
                    )

                    messagebox.showwarning(
                        "Review still required",
                        (
                            "This Redump review contains changes that dat-curator "
                            "cannot safely reconcile automatically yet.\n\n"
                            "The review gate has been left in place."
                        ),
                    )
                    return

                self.logger.log(
                    f"Redump review reconciled and gate removed: {changes_path}"
                )
                self.append_activity_log(
                    "Marked review complete for: Redump."
                )

            elif status.name == "nointro":
                selected_additions = {
                    key
                    for key, selected_var in self.nointro_review_addition_vars.items()
                    if selected_var.get()
                }

                gate = load_yaml(changes_path)
                nointro_yaml = SOURCES_DIR / "nointro.yaml"
                config = load_yaml(nointro_yaml)

                approved_removals = nointro_download_removals(
                    gate, config
                )

                if approved_removals:
                    names = "\n".join(
                        f"  - {section} / "
                        f"{subcategory + ' / ' if subcategory else ''}"
                        f"{name}"
                        for section, subcategory, name
                        in sorted(approved_removals)
                    )

                    confirmed_removals = messagebox.askyesno(
                        "Review unavailable No-Intro DATs",
                        (
                            "The following DATs are no longer available "
                            "in the latest No-Intro inventory, but are "
                            "currently selected for Download:\n\n"
                            f"{names}\n\n"
                            "Remove these unavailable DATs from your "
                            "Download selections?\n\n"
                            "This review will not delete existing DAT "
                            "files or archived Love Packs.\n\n"
                            "If these DATs reappear in a future inventory, "
                            "they will be reported as additions for review.\n\n"
                            "Select No to keep the review open."
                        ),
                        parent=self.root,
                    )

                    if not confirmed_removals:
                        self.set_status(
                            "No-Intro review remains open; "
                            "removed DATs were not approved."
                        )
                        return

                completed = complete_nointro_review(
                    project_root=SOURCES_DIR.parents[1],
                    nointro_yaml=SOURCES_DIR / "nointro.yaml",
                    nointro_changes=changes_path,
                    selected_additions=selected_additions,
                    approved_removals=approved_removals,
                )

                if not completed:
                    self.logger.log(
                        "No-Intro review could not be completed automatically."
                    )
                    self.append_activity_log(
                        "No-Intro review remains open; its configuration "
                        "was not reconciled."
                    )
                    self.set_status(
                        "No-Intro review could not be completed automatically."
                    )
                    messagebox.showwarning(
                        "Review still required",
                        (
                            "The No-Intro review could not be safely reconciled.\n\n"
                            "The review gate has been left in place. "
                            "Check for removed platforms or mismatched inventory data."
                        ),
                        parent=self.root,
                    )
                    return

                self.logger.log(
                    f"No-Intro review reconciled and gate removed: {changes_path}"
                )
                self.append_activity_log(
                    f"Marked review complete for: {status.label}."
                )

            else:
                if changes_path.exists():
                    changes_path.unlink()
                    self.logger.log(f"Review gate removed: {changes_path}")
                    self.append_activity_log(
                        f"Marked review complete for: {status.label}."
                    )
                else:
                    self.logger.log(
                        f"Review gate was already absent: {changes_path}"
                    )

        except (OSError, ValueError, TypeError) as error:
            self.logger.log(
                f"Failed to complete review for {status.label}: {error}"
            )
            self.set_status(f"Failed to mark review complete for {status.label}.")
            return

        source_name = self.selected_source_name

        self.refresh_statuses()

        for item in self.source_statuses:
            if item.name == source_name:
                self.show_source(item)
                break

        self.set_status(f"Review complete for {status.label}.")

    def start_batch_run(self):
        """Start a real batch run in a background worker thread."""
        if not self.ensure_configuration_ready():
            return
        if self.source_running or self.source_selection_dirty:
            return

        from .core import get_batch_readiness

        enabled_sources, blockers = get_batch_readiness()

        if not enabled_sources or blockers:
            self.update_run_all_button()
            if any(status.action_type == RECOVERY_REQUIRED for status in blockers):
                self.refresh_statuses()
                self.set_status("Deployment recovery required.")
            else:
                self.set_status("Run all is unavailable.")
            return

        # Construct the batch panel before locking the controls.
        self.show_batch_panel()

        self.batch_stop_event.clear()
        self.batch_completed_count = 0
        self.source_running = True

        # Lock the normal GUI controls.
        self.set_running_controls_locked(True)

        # Keep Stop full run available throughout batch processing.
        self.batch_stop_button.configure(state="normal")
        self.update_run_all_button()

        self.set_status("Running all enabled sources...")
        self.append_activity_log(
            "Starting full run of all enabled sources."
        )

        self.source_worker = threading.Thread(
            target=self.run_batch_worker,
            daemon=False,
        )
        self.source_worker.start()

    def run_batch_worker(self):
        """Execute the batch and forward progress to the GUI thread."""
        from .core import run_all_sources

        def report_batch_progress(event_type, details):
            self.batch_queue.put((event_type, details))

        def report_source_progress(event):
            self.batch_queue.put(("source_progress", event.copy()))

        self.logger.add_progress_listener(report_source_progress)

        try:
            batch_result = run_all_sources(
                self.logger,
                stop_event=self.batch_stop_event,
                progress_callback=report_batch_progress,
            )

            self.batch_queue.put(
                ("batch_finished", batch_result)
            )

        except Exception as error:
            self.logger.log(
                "GUI batch execution failed unexpectedly: "
                f"{type(error).__name__}: {error}"
            )

            self.batch_queue.put(
                ("batch_error", {
                    "error": f"{type(error).__name__}: {error}",
                })
            )

        finally:
            self.logger.remove_progress_listener(
                report_source_progress
            )

    def request_batch_stop(self):
        """Request a graceful stop after the current source finishes."""
        if not self.source_running:
            return

        self.batch_stop_event.set()

        self.batch_stop_button.configure(
            state="disabled",
            text="Stop requested",
        )

        self.batch_explanation_label.configure(
            text=(
                "Stop requested. The current source will finish "
                "processing before the full run stops."
            )
        )

        self.set_status("Stop requested — finishing current source.")
        self.append_activity_log(
            "Full-run stop requested; current source will finish first."
        )

    def process_batch_queue(self):
        """Apply batch execution events on Tkinter's main thread."""
        from .result import (
            BATCH_COMPLETED,
            BATCH_STOPPED,
            BATCH_FAILED,
            BATCH_BLOCKED,
            RESULT_COMPLETED,
            RESULT_REVIEW_REQUIRED,
        )

        try:
            while True:
                event_type, details = self.batch_queue.get_nowait()

                if event_type == "source_started":
                    name = details["source_name"]
                    label = details["source_label"]
                    index = details["current"]
                    total = details["total"]

                    self.batch_current_label.configure(
                        text=f"Processing source {index} of {total} — {label}"
                    )

                    self.batch_active_source = name

                    self.batch_current_bar.stop()
                    self.batch_current_bar.configure(
                        mode="indeterminate"
                    )
                    self.batch_current_bar.start()

                    self.batch_current_detail.configure(
                        text="Waiting for source progress..."
                    )

                    self.batch_result_labels[name].configure(
                        text=f"{label} — Running..."
                    )

                    self.set_status(
                        f"Running {label} ({index} of {total})..."
                    )

                    self.append_activity_log(
                        f"Batch source started: {label}."
                    )

                elif event_type == "source_progress":
                    source_name = details["source"]

                    # Ignore progress belonging to another source.
                    if source_name != getattr(
                        self, "batch_active_source", None
                    ):
                        continue

                    message = details["message"]
                    current = details["current"]
                    total = details["total"]

                    if current is None or total is None:
                        self.batch_current_bar.stop()
                        self.batch_current_bar.configure(
                            mode="indeterminate"
                        )
                        self.batch_current_bar.start()

                        self.batch_current_detail.configure(
                            text=message
                        )

                    else:
                        self.batch_current_bar.stop()
                        self.batch_current_bar.configure(
                            mode="determinate"
                        )
                        self.batch_current_bar.set(current / total)

                        item = details.get("item")
                        description = message

                        if item and item not in message:
                            description = f"{item} — {message}"

                        if (
                            source_name == "redump"
                            and details.get("phase") in (
                                "checking_systems",
                                "checking_bios",
                            )
                        ):
                            progress_text = description
                        else:
                            progress_text = (
                                f"{current} of {total} — {description}"
                            )

                        self.batch_current_detail.configure(
                            text=progress_text
                        )

                elif event_type == "source_finished":
                    name = details["source_name"]
                    label = details["source_label"]
                    outcome = details["outcome"]
                    total = details["total"]

                    self.batch_current_bar.stop()
                    self.batch_current_bar.configure(
                        mode="determinate"
                    )

                    if outcome == RESULT_COMPLETED:
                        self.batch_completed_count += 1
                        result_text = "Completed"
                        self.batch_current_bar.set(1)

                    elif details.get("review_reason") == RECOVERY_REQUIRED:
                        result_text = "Recovery required"
                        self.batch_current_bar.set(0)

                    elif outcome == RESULT_REVIEW_REQUIRED:
                        result_text = "Review required"
                        self.batch_current_bar.set(0)

                    else:
                        result_text = outcome.replace("_", " ").title()
                        self.batch_current_bar.set(0)

                    self.batch_result_labels[name].configure(
                        text=f"{label} — {result_text}"
                    )

                    completed = self.batch_completed_count

                    self.batch_overall_label.configure(
                        text=(
                            f"Overall progress — "
                            f"{completed} of {total} sources completed"
                        )
                    )

                    self.batch_overall_bar.set(
                        completed / total if total else 0
                    )

                    self.append_activity_log(
                        f"Batch source finished: {label} — {result_text}."
                    )

                elif event_type == "batch_finished":
                    batch_result = details

                    completed = batch_result.completed_count
                    total = batch_result.total_sources
                    outcome = batch_result.outcome

                    self.batch_current_bar.stop()
                    self.batch_active_source = None
                    self.source_running = False
                    self.source_worker = None
                    self.set_running_controls_locked(False)

                    self.batch_stop_button.configure(
                        state="disabled",
                        text="Stop full run",
                    )

                    self.batch_overall_label.configure(
                        text=(
                            f"Overall progress — "
                            f"{completed} of {total} sources completed"
                        )
                    )
                    self.batch_overall_bar.set(
                        completed / total if total else 0
                    )

                    if outcome == BATCH_COMPLETED:
                        message = (
                            f"Full run completed: "
                            f"{completed} of {total} sources."
                        )

                    elif outcome == BATCH_STOPPED:
                        message = (
                            f"Full run stopped at user's request: "
                            f"{completed} of {total} sources completed."
                        )

                    elif outcome == BATCH_FAILED:
                        failed_result = batch_result.results[-1]
                        message = (
                            f"Full run stopped at {failed_result.source_label}: "
                            f"{failed_result.message}"
                        )

                    elif outcome == BATCH_BLOCKED:
                        reasons = "; ".join(batch_result.blockers)
                        message = (
                            "Full run could not start: "
                            f"{reasons}"
                        )

                    else:
                        message = f"Full run ended: {outcome}."

                    self.batch_current_label.configure(
                        text="Current source — Finished"
                    )
                    self.batch_explanation_label.configure(
                        text=message
                    )

                    self.set_status(message)
                    self.append_activity_log(message)

                    # Update the source list without destroying the
                    # completed batch results panel.
                    if self.ensure_configuration_ready():
                        self.source_statuses = get_all_source_statuses()
                        self.populate_left_panel()
                        self.update_run_all_button()

                elif event_type == "batch_error":
                    message = (
                        "Full run failed unexpectedly: "
                        f"{details['error']}"
                    )

                    self.batch_current_bar.stop()
                    self.batch_active_source = None
                    self.source_running = False
                    self.source_worker = None
                    self.set_running_controls_locked(False)

                    self.batch_stop_button.configure(
                        state="disabled",
                        text="Stop full run",
                    )

                    self.batch_explanation_label.configure(
                        text=message
                    )

                    self.set_status(message)
                    self.append_activity_log(message)

                    if self.ensure_configuration_ready():
                        self.source_statuses = get_all_source_statuses()
                        self.populate_left_panel()
                        self.update_run_all_button()

        except queue.Empty:
            pass

        self.root.after(100, self.process_batch_queue)

    def show_batch_panel(self):
        """Create the full-run progress panel."""
        from .core import get_batch_readiness

        enabled_sources, blockers = get_batch_readiness()

        if (
            self.source_running
            or self.source_selection_dirty
            or not enabled_sources
            or blockers
        ):
            self.update_run_all_button()
            self.set_status("Run all is currently unavailable.")
            return

        self.current_page = "batch_preview"
        self.selected_source_name = None
        self.selected_source_label = None

        self.select_left_button(None)
        self.update_source_action_buttons()
        self.clear_right_panel()

        heading = ctk.CTkFrame(
            self.right_panel,
            fg_color="transparent",
        )
        heading.grid(
            row=0,
            column=0,
            sticky="ew",
            padx=16,
            pady=(16, 8),
        )
        heading.grid_columnconfigure(0, weight=1)

        title = ctk.CTkLabel(
            heading,
            text="Running all sources",
            font=ctk.CTkFont(size=20, weight="bold"),
            anchor="w",
        )
        title.grid(row=0, column=0, sticky="w")

        stop_button = ctk.CTkButton(
            heading,
            text="Stop full run",
            width=140,
            state="disabled",
            command=self.request_batch_stop,
        )
        self.batch_stop_button = stop_button
        stop_button.grid(row=0, column=1, sticky="e")

        content_outer, content = (
            self.create_scrollable_content_panel(self.right_panel)
        )
        content_outer.grid(
            row=1,
            column=0,
            sticky="nsew",
            padx=16,
            pady=(0, 16),
        )
        content.grid_columnconfigure(0, weight=1)

        explanation = ctk.CTkLabel(
            content,
            text=(
                "Clicking 'Stop full run' will take effect after "
                "the current source has finished processing."
            ),
            anchor="w",
            justify="left",
            wraplength=650,
        )
        explanation.grid(
            row=0,
            column=0,
            sticky="ew",
            padx=12,
            pady=(10, 20),
        )
        self.batch_explanation_label = explanation

        preview_notice = ctk.CTkLabel(
            content,
            text="Sources are processed sequentially.",
            font=ctk.CTkFont(weight="bold"),
            anchor="w",
        )
        preview_notice.grid(
            row=1,
            column=0,
            sticky="ew",
            padx=12,
            pady=(0, 20),
        )

        overall_label = ctk.CTkLabel(
            content,
            text=f"Overall progress — 0 of {len(enabled_sources)} sources completed",
            font=ctk.CTkFont(size=16, weight="bold"),
            anchor="w",
        )
        overall_label.grid(
            row=2,
            column=0,
            sticky="ew",
            padx=12,
            pady=(0, 8),
        )
        self.batch_overall_label = overall_label

        overall_bar = ctk.CTkProgressBar(content)
        overall_bar.grid(
            row=3,
            column=0,
            sticky="ew",
            padx=12,
            pady=(0, 24),
        )
        overall_bar.set(0)
        self.batch_overall_bar = overall_bar

        current_label = ctk.CTkLabel(
            content,
            text="Current source — Not started",
            font=ctk.CTkFont(size=16, weight="bold"),
            anchor="w",
        )
        current_label.grid(
            row=4,
            column=0,
            sticky="ew",
            padx=12,
            pady=(0, 8),
        )
        self.batch_current_label = current_label

        current_bar = ctk.CTkProgressBar(content)
        current_bar.grid(
            row=5,
            column=0,
            sticky="ew",
            padx=12,
            pady=(0, 20),
        )
        current_bar.set(0)
        self.batch_current_bar = current_bar

        current_detail = ctk.CTkLabel(
            content,
            text="Waiting for source progress...",
            anchor="w",
            justify="left",
            wraplength=650,
        )
        current_detail.grid(
            row=6,
            column=0,
            sticky="ew",
            padx=12,
            pady=(0, 20),
        )
        self.batch_current_detail = current_detail

        results_heading = ctk.CTkLabel(
            content,
            text="Source results",
            font=ctk.CTkFont(size=16, weight="bold"),
            anchor="w",
        )
        results_heading.grid(
            row=7,
            column=0,
            sticky="ew",
            padx=12,
            pady=(0, 8),
        )

        self.batch_result_labels = {}

        for row_number, status in enumerate(enabled_sources, start=8):
            label = ctk.CTkLabel(
                content,
                text=f"{status.label} — Not started",
                anchor="w",
            )
            label.grid(
                row=row_number,
                column=0,
                sticky="ew",
                padx=20,
                pady=4,
            )

            self.batch_result_labels[status.name] = label

        self.set_status("Preparing full run...")

    def show_recovery_panel(self, report=None, target=None):
        """Show shared recovery diagnostics and advisory action availability."""
        self.current_page = "recovery"
        self.selected_source_name = None
        self.selected_source_label = None
        self.current_selection_tree = []
        self.run_source_button = None
        self.source_action_labels = {}
        self.recovery_target = target
        self.select_left_button(None)
        self.update_source_action_buttons()
        self.clear_right_panel()

        heading = ctk.CTkFrame(self.right_panel, fg_color="transparent")
        heading.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 8))
        heading.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            heading, text="Deployment recovery",
            font=ctk.CTkFont(size=20, weight="bold"), anchor="w",
        ).grid(row=0, column=0, sticky="w")

        allowed = target[2] if target is not None else ()
        ctk.CTkButton(
            heading, text="Inspect recovery", command=self.start_recovery_inspection,
        ).grid(row=0, column=1, padx=(0, 8))
        for column, action, label in (
            (2, "resume", "Resume deployment"),
            (3, "rollback", "Roll back deployment"),
        ):
            ctk.CTkButton(
                heading, text=label,
                state="normal" if action in allowed else "disabled",
                command=lambda selected=action: self.start_recovery_action(selected),
            ).grid(row=0, column=column, padx=(0, 8))

        outer, content = self.create_scrollable_content_panel(self.right_panel)
        outer.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
        content.grid_columnconfigure(1, weight=1)

        self.create_section(
            content, 0, "Recovery report",
            report if report is not None else (
                "Inspect recovery to check unfinished transactions. "
                "Resume and rollback require fresh verification and explicit confirmation."
            ),
        )

    def start_recovery_inspection(self):
        """Inspect recovery in the background, without touching deployment state."""
        if not self.ensure_configuration_ready():
            return
        if self.source_running:
            return

        if self.source_selection_dirty and not self.confirm_switch_away_from_dirty_source(
            "Deployment recovery"
        ):
            return

        self.show_recovery_panel("Inspecting transaction state...")
        self.source_running = True
        self.set_status("Inspecting deployment recovery...")
        self.set_running_controls_locked(True)
        self.source_worker = threading.Thread(
            target=self.run_recovery_inspection_worker, daemon=False,
        )
        self.source_worker.start()

    def run_recovery_inspection_worker(self):
        """Inspect journals and DATs without calling Tk from the worker."""
        try:
            report, target = inspect_recovery_for_gui(PROJECT_ROOT)
        except Exception as error:
            report, target = f"Recovery inspection failed: {error}", None
        self.source_result_queue.put(("recovery_inspected", (report, target)))

    def start_recovery_action(self, action):
        """Start a requested action; the worker obtains locked confirmation."""
        if not self.ensure_configuration_ready():
            return
        target = self.recovery_target
        if (
            self.source_running or self.source_selection_dirty
            or self.current_page != "recovery" or target is None
            or action not in target[2]
        ):
            return

        source, transaction, _ = target
        self.show_recovery_panel(f"Preparing verified {action} for {source}/{transaction}...")
        self.source_running = True
        self.set_status(f"Preparing deployment {action}...")
        self.set_running_controls_locked(True)
        self.source_worker = threading.Thread(
            target=self.run_recovery_action_worker,
            args=(action, source, transaction),
            daemon=False,
        )
        self.source_worker.start()

    def run_recovery_action_worker(self, action, source, transaction):
        """Use the CLI recovery engine; request confirmation on the GUI thread."""
        self.run_confirmed_operation_worker(
            action,
            lambda emit, confirm: run_recovery_action(
                PROJECT_ROOT, action, source, transaction, emit=emit, confirm=confirm,
            ),
            "recovery_finished", "recovery_stopped",
        )

    def run_confirmed_operation_worker(self, action, operation, completed, stopped):
        """Share worker, logging and main-thread confirmation for both operations."""
        messages = []

        def emit(message):
            messages.append(message)
            try:
                self.logger.log(message)
            except Exception:
                # A log write failure must not strand a recovery worker.
                pass

        def confirm(_prompt):
            # The recovery engine holds the OS lock until this reply arrives
            # and the transaction has been revalidated and executed.
            replies = queue.Queue(maxsize=1)
            self.source_result_queue.put((
                "recovery_confirmation", ("\n".join(messages), action, replies),
            ))
            return replies.get()

        success = False
        try:
            success = operation(emit, confirm)
        except Exception as error:
            emit(f"Operation failed: {error}")
        self.source_result_queue.put((
            completed if success else stopped,
            ("\n".join(messages), None),
        ))

    def handle_recovery_confirmation(self, payload):
        """Confirm the locked recovery preview on Tk's main thread."""
        report, action, replies = payload
        answer = ""
        try:
            questions = {
                "resume": "Resume this deployment?",
                "rollback": "Roll back this deployment?",
                "prune": "Reclaim these verified temporary transaction payloads?",
            }
            if action == "prune":
                # Show the full locked report in Settings; keep the modal
                # concise even when many historical journals have accumulated.
                self.maintenance_report.configure(text=report)
                lines = report.splitlines()
                summary = next(
                    (index for index, line in enumerate(lines)
                     if line.startswith("Verified terminal journals:")),
                    0,
                )
                report = "\n".join(lines[summary:])
            if messagebox.askyesno(
                "Confirm transaction maintenance" if action == "prune"
                else "Confirm deployment recovery",
                report + "\n\n" + questions[action],
                icon="warning",
                default=messagebox.NO,
                parent=self.root,
            ) is True:
                # Translate explicit GUI approval into the existing engine's
                # confirmation token; the CLI still requires typed input.
                answer = action.upper()
        except Exception as error:
            try:
                self.logger.log(f"Recovery confirmation unavailable: {error}")
            except Exception:
                pass
        finally:
            replies.put(answer)

    def show_welcome(self):
        """Show the default welcome page."""
        self.current_page = "welcome"
        self.selected_source_name = None
        self.selected_source_label = None
        self.update_source_action_buttons()

        self.clear_right_panel()

        title = ctk.CTkLabel(
            self.right_panel,
            text="Welcome to dat-curator",
            font=ctk.CTkFont(size=20, weight="bold"),
            anchor="w",
        )
        title.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 8))

        content_outer, content = self.create_scrollable_content_panel(self.right_panel)
        content_outer.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
        content.grid_columnconfigure(0, weight=1)
        content.grid_columnconfigure(1, weight=1)

        self.create_section(
            content,
            0,
            "Overview",
            (
                "dat-curator helps obtain, organise, archive and deploy "
                "DAT files from supported preservation projects.\n\n"
                f"{SUPPORTED_SOURCES_TEXT}\n\n"
                "Use Sources to choose which DAT collections dat-curator "
                "should manage. Use Settings to configure DAT deployment "
                "folders, archive retention and safety options.\n\n"
                "Sources marked as needing review require attention "
                "before they can run."
            ),
        )

        recovery_status = next(
            (status for status in self.source_statuses
             if status.action_type == RECOVERY_REQUIRED),
            None,
        )
        if recovery_status is not None:
            self.create_section(
                content, 2, "Deployment recovery required",
                recovery_status.detail + "\n\n" + GUI_RECOVERY_GUIDANCE,
            )
            ctk.CTkButton(
                content, text="Inspect recovery", command=self.start_recovery_inspection,
            ).grid(row=4, column=0, sticky="w", padx=12, pady=(4, 8))
            self.set_status("Deployment recovery required.")
        else:
            self.set_status("Welcome.")

        self.create_source_links(
            content, 5 if recovery_status is not None else 2, PROJECT_LINKS,
        )

    def show_about(self):
        """Show application information."""
        if not self.ensure_configuration_ready():
            return
        self.current_page = "about"
        self.selected_source_name = None
        self.selected_source_label = None
        self.update_source_action_buttons()

        self.clear_right_panel()

        title = ctk.CTkLabel(
            self.right_panel,
            text="About dat-curator",
            font=ctk.CTkFont(size=20, weight="bold"),
            anchor="w",
        )
        title.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 8))

        content_outer, content = self.create_scrollable_content_panel(self.right_panel)
        content_outer.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 16))
        content.grid_columnconfigure(0, weight=1)
        content.grid_columnconfigure(1, weight=1)

        self.create_section(
            content,
            0,
            "dat-curator",
            (
                f"Version: {__version__}\n\n"
                "dat-curator is a free, independent application for "
                "acquiring, organising, archiving and deploying DAT files "
                "from supported preservation projects.\n\n"
                f"{SUPPORTED_SOURCES_TEXT}\n\n"
                "DAT files can be used with compatible ROM management "
                "software, including RomVault, clrmamepro and RomCenter. "
                "dat-curator does not scan or manage ROM collections."
            ),
        )

        self.create_source_links(content, 2, PROJECT_LINKS)
        self.set_status("About dat-curator.")


def run_gui(logger):
    """Launch the dat-curator GUI."""
    logger.log("Launching dat-curator GUI.")

    root = ctk.CTk()
    root.attributes("-topmost", True)
    root.lift()
    root.focus_force()
    root.after(500, lambda: root.attributes("-topmost", False))

    gui = DatCuratorGUI(root, logger)

    root.mainloop()

    logger.remove_listener(gui.append_logger_message)
    logger.remove_listener(gui.append_activity_log)

    logger.log("Closing dat-curator GUI.")
