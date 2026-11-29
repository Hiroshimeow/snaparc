# FloatingWindow.py
import tkinter as tk
from tkinter import font as tkfont, simpledialog
import xml.etree.ElementTree as ET
import os
import threading
from collections import deque
import sys
import unicodedata
import base64

from src.utils.DataPacket import DataPacket
from src.platform.corner_placement import clamp_native_window
from src.plugins.snap_history import SnapHistoryManager
from src.utils.prompt_store import save_prompt_to_toml
from src.gui.markdown_core import parse_markdown
from src.gui.mermaid_renderer import MERMAID_VERSION, get_shared_mermaid_renderer

# Chat-in-Workspace and legacy ChatUI have been removed in v1.1 in favor of the unified Chat Screen (Ctrl+Shift+Alt+X).
WORKSPACE_UI_AVAILABLE = False
CHAT_UI_AVAILABLE = False
MAX_OPEN_FLOAT_WINDOWS = 6

CONFIG_FILE = "data/float_config.xml"
FLOAT_WINDOW_LIST = []  # Global list to manage active windows
FLOAT_WINDOW_LIST_LOCK = threading.Lock()
_pending_window_requests = deque()
_window_request_active = False
MAIN_CONFIG_FILE = "config.yaml"  # Define path to the main config file

FLOAT_UI_THEMES = {
    "dark": {
        "window_bg": "#181818",
        "header_bg": "#262626",
        "text_bg": "#181818",
        "text_fg": "#E6E6E6",
        "muted_fg": "#A0A0A0",
        "button_fg": "#D0D0D0",
        "disabled_fg": "#666666",
        "active_bg": "#3A3A3A",
        "scrollbar_bg": "#333333",
        "popup_bg": "#202020",
        "popup_fg": "#E6E6E6",
        "popup_select_bg": "#3A3A3A",
        "popup_select_fg": "#FFFFFF",
        "stt_idle_fg": "#64B5F6",
    },
    "light": {
        "window_bg": "white",
        "header_bg": "lightgray",
        "text_bg": "white",
        "text_fg": "#DB2E8D",
        "muted_fg": "gray",
        "button_fg": "#333333",
        "disabled_fg": "#BBBBBB",
        "active_bg": "gray",
        "scrollbar_bg": "lightgrey",
        "popup_bg": "#F5EAEA",
        "popup_fg": "#222222",
        "popup_select_bg": "#F4C7C3",
        "popup_select_fg": "#7F1D1D",
        "stt_idle_fg": "#1565C0",
    },
}


class ConfigManager:
    # ... (ConfigManager class giữ nguyên) ...
    DEFAULT_CONFIG = {
        "x": 100,
        "y": 100,
        "width": 400,
        "height": 200,
        "hotkey": "Ctrl+Shift+Z",
        "theme": "dark",
    }

    @staticmethod
    def load_config():
        if not os.path.exists(CONFIG_FILE):
            ConfigManager.save_config(
                **ConfigManager.DEFAULT_CONFIG
            )  # Lưu config mặc định nếu chưa có
            return ConfigManager.DEFAULT_CONFIG.copy()
        try:
            tree = ET.parse(CONFIG_FILE)
            root = tree.getroot()
            config = {
                "x": int(root.findtext("x", ConfigManager.DEFAULT_CONFIG["x"])),
                "y": int(root.findtext("y", ConfigManager.DEFAULT_CONFIG["y"])),
                "width": int(
                    root.findtext("width", ConfigManager.DEFAULT_CONFIG["width"])
                ),
                "height": int(
                    root.findtext("height", ConfigManager.DEFAULT_CONFIG["height"])
                ),
                "hotkey": root.findtext(
                    "hotkey", ConfigManager.DEFAULT_CONFIG["hotkey"]
                ),
                "theme": (
                    root.findtext("theme", ConfigManager.DEFAULT_CONFIG["theme"])
                    or ConfigManager.DEFAULT_CONFIG["theme"]
                ).strip().lower(),
            }
            if config["theme"] not in FLOAT_UI_THEMES:
                config["theme"] = ConfigManager.DEFAULT_CONFIG["theme"]
            # Đảm bảo kích thước tối thiểu
            config["width"] = max(150, config["width"])
            config["height"] = max(80, config["height"])
            return config
        except (ET.ParseError, ValueError, TypeError) as e:
            print(f"Error reading {CONFIG_FILE}: {e}. Using default.")
            return ConfigManager.DEFAULT_CONFIG.copy()

    @staticmethod
    def save_config(x, y, width, height, hotkey=None, theme=None):
        root = ET.Element("config")
        ET.SubElement(root, "x").text = str(int(x))
        ET.SubElement(root, "y").text = str(int(y))
        ET.SubElement(root, "width").text = str(int(width))
        ET.SubElement(root, "height").text = str(int(height))
        # Lấy hotkey hiện tại nếu không được cung cấp
        if hotkey is None:
            try:
                current_config = ConfigManager.load_config()
                hotkey = current_config.get(
                    "hotkey", ConfigManager.DEFAULT_CONFIG["hotkey"]
                )
            except Exception:
                hotkey = ConfigManager.DEFAULT_CONFIG["hotkey"]
        ET.SubElement(root, "hotkey").text = hotkey
        if theme is None:
            try:
                current_config = ConfigManager.load_config()
                theme = current_config.get("theme", ConfigManager.DEFAULT_CONFIG["theme"])
            except Exception:
                theme = ConfigManager.DEFAULT_CONFIG["theme"]
        theme = str(theme).strip().lower()
        if theme not in FLOAT_UI_THEMES:
            theme = ConfigManager.DEFAULT_CONFIG["theme"]
        ET.SubElement(root, "theme").text = theme
        tree = ET.ElementTree(root)
        try:
            tree.write(CONFIG_FILE, encoding="utf-8", xml_declaration=True)
        except Exception as e:
            print(f"Error saving config: {e}")




def fix_prompt_change(
    config_path="config.yaml",
    key="prompt_fix_grammar",
    new_value="NEW VALUE",
):
    return save_prompt_to_toml(config_path, key, new_value)


class FloatingWindow:
    # --- HÀM ĐÃ THAY ĐỔI (SỬA LỖI THỨ TỰ KHỞI TẠO) ---
    def __init__(self, master, packet: DataPacket, model_name=None, prompt_name=None):
        try:
            self._initialize(master, packet, model_name, prompt_name)
        except Exception:
            self._rollback_initialization()
            raise

    def _rollback_initialization(self):
        self._cancel_timer_loop()
        win = getattr(self, "win", None)
        textbox = getattr(self, "textbox", None)
        for owner, job in ((win, getattr(textbox, "_md_timer", None)),):
            if owner is not None and job:
                try:
                    owner.after_cancel(job)
                except Exception:
                    pass
        if win is not None:
            try:
                win.destroy()
            except Exception as exc:
                print(f"Error rolling back floating window: {exc}")
        alive = _window_may_be_alive(self)
        if not alive:
            self._unsubscribe_corner()
        elif getattr(self, "_corner_bridge", None) is None:
            try:
                self._subscribe_corner()
            except Exception as exc:
                print(f"Corner subscription rollback failed: {exc}")
        with FLOAT_WINDOW_LIST_LOCK:
            if not alive and self in FLOAT_WINDOW_LIST:
                FLOAT_WINDOW_LIST.remove(self)
            elif alive and self not in FLOAT_WINDOW_LIST:
                FLOAT_WINDOW_LIST.append(self)

    def _initialize(
        self, master, packet: DataPacket, model_name=None, prompt_name=None
    ):
        # print("FloatingWindow init called from:")
        # traceback.print_stack()

        if not isinstance(master, tk.Tk) and not isinstance(master, tk.Toplevel):
            raise TypeError("master must be a tk.Tk or tk.Toplevel instance")
        self.master = master
        self.packet = packet
        # Lấy dữ liệu từ các thuộc tính của packet
        self.ans = packet.ans
        self.image_path = packet.image_path
        self.original_timestamp_str = packet.original_timestamp_str
        self.rerun_prompt_callback = packet.rerun_prompt_callback
        self.model_name = model_name or packet.model_name or "Unknown"
        self.current_model_name = self.model_name
        self.prompt_name = prompt_name or packet.prompt_name or "Unknown"
        self.record_audio_callback = packet.record_audio_callback
        self.transcribe_callback = packet.transcribe_callback
        self.select_audio_files_callback = getattr(packet, "select_audio_files_callback", None)
        self.toggle_follow_callback = getattr(packet, "toggle_follow_callback", None)
        self.get_follow_state_callback = getattr(packet, "get_follow_state_callback", None)
        self.get_audio_stt_state_callback = getattr(
            packet, "get_audio_stt_state_callback", None
        )
        self._markdown_tags = (
            "bold", "italic", "h1", "h2", "h3", "inline_code", "code_block",
            "blockquote", "list", "table", "hr", "link", "hidden",
        )
        self._markdown_revision = 0

        self.config = ConfigManager.load_config()
        self.theme_name = self.config.get("theme", ConfigManager.DEFAULT_CONFIG["theme"])
        self.theme = FLOAT_UI_THEMES.get(self.theme_name, FLOAT_UI_THEMES["dark"])
        self.visible = True
        self._move_start_x = 0
        self._move_start_y = 0
        self._win_x = 0
        self._win_y = 0
        self._resize_right_start_x = 0
        self._resize_right_start_y = 0
        self._orig_width = 0
        self._orig_height = 0
        self._resize_left_start_x = 0
        self._resize_left_start_y = 0
        self._orig_width_left = 0
        self._orig_height_left = 0
        self._orig_win_x = 0
        self.pin_popup = None
        self.pin_listbox = None
        self.pin_item_menu = None
        self._pinned_entries_cache = []

        self.ghost_window = None
        self.offset_x = 0
        self.offset_y = 0

        self.win = tk.Toplevel(self.master)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.attributes("-alpha", 0.9)
        self.win.config(bg=self.theme["window_bg"])  # Màu nền cửa sổ

        try:
            x, y = self.config["x"], self.config["y"]
            w, h = max(150, self.config["width"]), max(80, self.config["height"])
            screen_w = self.master.winfo_screenwidth()
            screen_h = self.master.winfo_screenheight()
            if x + w < 50:
                x = 50
            if y + h < 50:
                y = 50
            if x > screen_w - 50:
                x = screen_w - w - 50
            if y > screen_h - 50:
                y = screen_h - h - 50
            x = max(0, x)
            y = max(0, y)
            self.win.geometry(f"{w}x{h}+{x}+{y}")
        except Exception as e:
            print(f"Error setting initial geometry: {e}. Using default.")
            self.win.geometry("400x200+100+100")

        self.header = tk.Frame(self.win, bg=self.theme["header_bg"], height=20, cursor="fleur")
        self.header.pack(fill=tk.X, side=tk.TOP)
        self.header.bind("<ButtonPress-1>", self.start_move)
        self.header.bind("<B1-Motion>", self.do_move)
        self.header.bind(
            "<ButtonRelease-1>", self.end_move
        )  # <<< SỰ KIỆN MỚI KHI THẢ CHUỘT
        # Gán sự kiện cho các thành phần khác trong header nếu có
        for child in self.header.winfo_children():
            child.bind("<ButtonPress-1>", self.start_move)
            child.bind("<B1-Motion>", self.do_move)
            child.bind("<ButtonRelease-1>", self.end_move)

        # BƯỚC 1: TẠO WIDGET LABEL TRƯỚC
        self.info_label = tk.Label(
            self.header, text="", bg=self.theme["header_bg"], fg=self.theme["muted_fg"], font=("Arial", 8)
        )
        self.info_label.pack(side=tk.LEFT, padx=5, pady=2)

        # Explicitly bind drag events to the label so user can drag by the text area
        self.info_label.bind("<ButtonPress-1>", self.start_move)
        self.info_label.bind("<B1-Motion>", self.do_move)
        self.info_label.bind("<ButtonRelease-1>", self.end_move)

        self.close_btn = tk.Button(
            self.header,
            text="X",
            command=self.close,
            bd=0,
            bg="red",
            fg="white",
            padx=5,
            pady=0,
            activebackground="darkred",
            activeforeground="white",
            font=("Arial", 8, "bold"),
            relief=tk.FLAT,
            cursor="hand2",
        )
        self.close_btn.pack(side=tk.RIGHT, padx=2, pady=2)

        # Record button: starts/stops the shared audio capture flow.
        self.record_btn = tk.Button(
            self.header,
            text="⚫",
            command=self.toggle_recording,
            bd=0,
            bg=self.theme["header_bg"],
            fg="red",
            padx=5,
            pady=0,
            activebackground="gray",
            activeforeground="darkred",
            font=("Arial", 8),
            relief=tk.FLAT,
            cursor="hand2",
        )
        self.record_btn.pack(side=tk.RIGHT, padx=2, pady=2)

        # ADD: Pause Button (Triangle) - Initially disabled
        self.pause_btn = tk.Button(
            self.header,
            text="▶",
            command=self.toggle_pause,
            bd=0,
            bg=self.theme["header_bg"],
            fg="orange",
            padx=5,
            pady=0,
            activebackground="gray",
            activeforeground="darkorange",
            font=("Arial", 8),
            relief=tk.FLAT,
            cursor="hand2",
            state="disabled",
        )
        self.pause_btn.pack(side=tk.RIGHT, padx=2, pady=2)

        # ADD: STT Button
        self.transcribe_btn = tk.Button(
            self.header,
            text="STT",
            command=self.toggle_transcription,
            bd=0,
            bg=self.theme["header_bg"],
            fg=self.theme["stt_idle_fg"],
            padx=5,
            pady=0,
            activebackground="gray",
            activeforeground="darkblue",
            font=("Arial", 7, "bold"),
            relief=tk.FLAT,
            cursor="hand2",
        )
        self.transcribe_btn.pack(side=tk.RIGHT, padx=2, pady=2)
        self.transcribe_btn.bind("<Button-3>", self.show_stt_menu)
        self.build_stt_menu()

        self.follow_status_label = tk.Label(
            self.header,
            text="F0",
            bg=self.theme["header_bg"],
            fg="#888",
            font=("Arial", 7),
        )
        self.follow_status_label.pack(side=tk.RIGHT, padx=(2, 1), pady=2)

        self.follow_btn = tk.Button(
            self.header,
            text="F",
            command=self.toggle_follow,
            bd=0,
            bg=self.theme["header_bg"],
            fg="#C62828",
            padx=5,
            pady=0,
            activebackground="gray",
            activeforeground="#8E0000",
            font=("Arial", 8, "bold"),
            relief=tk.FLAT,
            cursor="hand2",
        )
        self.follow_btn.pack(side=tk.RIGHT, padx=(2, 2), pady=2)

        # ADD: Filename Label
        self.file_label = tk.Label(
            self.header, text="", bg=self.theme["header_bg"], fg=self.theme["muted_fg"], font=("Arial", 7, "italic")
        )
        self.file_label.pack(side=tk.RIGHT, padx=2, pady=2)
        self.file_label.bind("<Double-Button-1>", self.open_audio_file)

        # ADD: Timer Label
        self.timer_label = tk.Label(
            self.header, text="", bg=self.theme["header_bg"], fg="red", font=("Arial", 8, "bold")
        )
        self.timer_label.pack(side=tk.RIGHT, padx=5, pady=2)

        self.pin_btn = tk.Button(
            self.header,
            text="PIN",
            command=self._show_pin_popup,
            bd=0,
            bg="#C62828",
            fg="white",
            padx=5,
            pady=0,
            activebackground="#8E0000",
            activeforeground="white",
            font=("Arial", 8, "bold"),
            relief=tk.FLAT,
            cursor="hand2",
        )
        self.pin_btn.pack(side=tk.RIGHT, padx=3, pady=2)

        # --- Snap History Navigation ---
        self.snap_history = SnapHistoryManager.get_instance()
        if not getattr(packet, 'skip_history', False):
            self.snap_history.push(packet)  # Push current entry

        self.nav_next_btn = tk.Button(
            self.header, text="▶", command=self._nav_next,
            bd=0, bg=self.theme["header_bg"], fg=self.theme["disabled_fg"], padx=3, pady=0,
            activebackground="gray", font=("Arial", 8),
            relief=tk.FLAT, cursor="hand2", state="disabled",
        )
        self.nav_next_btn.pack(side=tk.RIGHT, padx=1, pady=2)

        self.nav_back_btn = tk.Button(
            self.header, text="◀", command=self._nav_back,
            bd=0, bg=self.theme["header_bg"], fg=self.theme["disabled_fg"], padx=3, pady=0,
            activebackground="gray", font=("Arial", 8),
            relief=tk.FLAT, cursor="hand2", state="disabled",
        )
        self.nav_back_btn.pack(side=tk.RIGHT, padx=1, pady=2)

        self.nav_counter_label = tk.Label(
            self.header, text="", bg=self.theme["header_bg"], fg=self.theme["muted_fg"],
            font=("Arial", 7),
        )
        self.nav_counter_label.pack(side=tk.RIGHT, padx=2, pady=2)
        self._update_nav_buttons()  # Reflect loaded history state
        self._update_pin_button()
        self.refresh_follow_state()
        # --- End Snap History Navigation ---

        self._update_info_label()

        # --- Body setup ---
        self.body = tk.Frame(self.win, bg=self.theme["window_bg"])
        self.body.pack(fill=tk.BOTH, expand=True, side=tk.TOP)

        self.scrollbar = tk.Scrollbar(
            self.body,
            width=12,
            bg=self.theme["scrollbar_bg"],
            activebackground=self.theme["active_bg"],
            troughcolor=self.theme["window_bg"],
            relief=tk.FLAT,
            borderwidth=0,
        )
        self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y, pady=(0, 15), padx=(0, 2))

        self.textbox = tk.Text(
            self.body,
            wrap=tk.WORD,
            bg=self.theme["text_bg"],
            fg=self.theme["text_fg"],
            insertbackground=self.theme["text_fg"],
            font=("Arial", 12),
            bd=0,
            highlightthickness=0,
            yscrollcommand=self._on_text_scroll,
            relief=tk.FLAT,
        )
        self.textbox.insert(tk.END, self.ans)
        self._setup_tags()
        self._parse_markdown()
        self._setup_markdown_mutation_tracking()

        self.win.bind("<Control-n>", self.handle_ctrl_n)

        self.textbox.pack(
            side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(10, 0), pady=(0, 15)
        )
        self.scrollbar.config(command=self.textbox.yview)

        self.win.update_idletasks()
        max_initial_height = self.master.winfo_screenheight() * 0.8
        current_height = self.win.winfo_height()
        if current_height > max_initial_height:
            self.win.geometry(f"{self.win.winfo_width()}x{int(max_initial_height)}")

        self.resizer_right = tk.Label(
            self.win, text="⤡", bg=self.theme["header_bg"], cursor="bottom_right_corner", fg=self.theme["muted_fg"]
        )
        self.resizer_right.place(relx=1.0, rely=1.0, anchor="se")
        self.resizer_right.bind("<ButtonPress-1>", self.start_resize_right)
        self.resizer_right.bind("<B1-Motion>", self.do_resize_right)

        self.resizer_left = tk.Label(
            self.win, text="⤢", bg=self.theme["header_bg"], cursor="bottom_left_corner", fg=self.theme["muted_fg"]
        )
        self.resizer_left.place(relx=0.0, rely=1.0, anchor="sw")
        self.resizer_left.bind("<ButtonPress-1>", self.start_resize_left)
        self.resizer_left.bind("<B1-Motion>", self.do_resize_left)

        # --- THAY ĐỔI: THÊM MENU CHUỘT PHẢI ---
        self.build_context_menu()
        self.win.bind("<Escape>", self.close)
        self.win.bind(
            "<Triple-Button-1>", self.tripple_left_click_rerun
        ) 
        self.win.bind("<Double-Button-3>", self.show_context_menu)  # Bind chuột phải

        # -----------------------------------------

        # Start timer loop LAST
        self._start_timer_loop()

        # global FLOAT_WINDOW_LIST
        with FLOAT_WINDOW_LIST_LOCK:
            FLOAT_WINDOW_LIST.append(self)
        self.win.deiconify()
        self.win.lift()
        self._subscribe_corner()
        print(f"FloatingWindow initialized. Total windows: {len(FLOAT_WINDOW_LIST)}")

    def _start_timer_loop(self):
        """Polls audio duration to update timer label."""
        if not self.win.winfo_exists():
            return
        duration = 0

        # print("DEBUG: Timer Loop Tick")
        if (
            self.packet
            and hasattr(self.packet, "get_audio_duration_callback")
            and self.packet.get_audio_duration_callback
        ):
            try:
                duration = self.packet.get_audio_duration_callback()
                # print(f"DEBUG: Duration {duration}")
                if duration > 0:
                    minutes = int(duration // 60)
                    seconds = int(duration % 60)
                    timer_text = f"{minutes:02}:{seconds:02}"
                    if self.timer_label.cget("text") != timer_text:
                        self.timer_label.config(text=timer_text)
                    # Sync record button if needed (simple visual check)
                    if (
                        self.record_btn.cget("text") != "🟥"
                        or self.record_btn.cget("fg") != "darkred"
                    ):
                        self.record_btn.config(text="🟥", fg="darkred")
                    # Enable pause button when recording
                    if self.pause_btn.cget("state") == "disabled":
                        self.pause_btn.config(state="normal")
                else:
                    if self.timer_label.cget("text"):
                        self.timer_label.config(text="")
                    if self.record_btn.cget("text") == "🟥":  # Reset if stopped
                        self.record_btn.config(text="⚫", fg="red")
                        self.pause_btn.config(state="disabled", text="▶", fg="orange")

            except Exception as e:
                print(f"Timer error: {e}")
                pass
        self.refresh_audio_stt_state()
        next_interval = 500 if duration > 0 else 1000
        self._timer_job = self.win.after(next_interval, self._start_timer_loop)

    def _cancel_timer_loop(self):
        if getattr(self, "_timer_job", None):
            try:
                self.win.after_cancel(self._timer_job)
            except Exception:
                pass
            self._timer_job = None

    def toggle_recording(self):
        """Toggles audio recording via callback."""
        if self.packet and self.packet.record_audio_callback:
            try:
                # Expect tuple now, passing self as window_instance
                if self.packet.record_audio_callback:
                    # Check if callback accepts kwargs (flexible check not easy in Py, assuming we update main.py)
                    result = self.packet.record_audio_callback(window_instance=self)
                else:
                    return

                if isinstance(result, tuple):
                    is_recording, saved_path = result
                else:
                    is_recording = result
                    saved_path = None

                # Update button visual
                if is_recording:
                    self.record_btn.config(text="🟥", fg="darkred")
                    self.pause_btn.config(
                        state="normal", text="⏸", fg="red"
                    )  # Enable and show Pause icon
                    self.file_label.config(text="Recording...")
                else:
                    self.record_btn.config(text="⚫", fg="red")
                    self.pause_btn.config(
                        state="disabled", text="▶", fg="orange"
                    )  # Disable and reset pause button
                    if saved_path:
                        self.set_file_label(saved_path)
            except Exception as e:
                print(f"Error toggling recording: {e}")
        else:
            print("DEBUG: No record callback available")

    def toggle_pause(self):
        """Toggles pause/resume state via callback."""
        if self.packet and self.packet.pause_audio_callback:
            try:
                is_paused = self.packet.pause_audio_callback()
                # Update button visual
                # Update button visual
                if is_paused:
                    self.pause_btn.config(
                        text="▶", fg="orange"
                    )  # Paused -> Show Play to resume
                    self.file_label.config(text="Paused")
                else:
                    self.pause_btn.config(
                        text="⏸", fg="red"
                    )  # Recording -> Show Pause to pause
                    self.file_label.config(text="Recording...")
            except Exception as e:
                print(f"Error toggling pause: {e}")
        else:
            print("DEBUG: No pause callback available")

    def toggle_transcription(self):
        """Runs STT on the latest shared recording snapshot."""
        self.trigger_stt_latest()

    def build_stt_menu(self):
        self.stt_menu = tk.Menu(self.win, tearoff=0)
        self.stt_menu.add_command(label="Transcribe latest recording", command=self.trigger_stt_latest)
        self.stt_menu.add_command(label="Transcribe audio files...", command=self.trigger_stt_files)

    def show_stt_menu(self, event=None):
        if not getattr(self, "stt_menu", None):
            return
        try:
            if event is not None:
                x_root = event.x_root
                y_root = event.y_root
            else:
                x_root = self.transcribe_btn.winfo_rootx()
                y_root = self.transcribe_btn.winfo_rooty() + self.transcribe_btn.winfo_height()
            self.stt_menu.tk_popup(x_root, y_root)
        finally:
            self.stt_menu.grab_release()

    def trigger_stt_latest(self):
        if self.packet and self.packet.transcribe_callback:
            try:
                self.packet.transcribe_callback(self)
            except Exception as e:
                print(f"Error triggering latest STT: {e}")

    def trigger_stt_files(self):
        callback = getattr(self.packet, "select_audio_files_callback", None)
        if callback:
            try:
                callback(parent=self.win)
            except Exception as e:
                print(f"Error triggering file STT: {e}")

    def _stt_idle_fg(self):
        theme = getattr(self, "theme", None) or FLOAT_UI_THEMES["light"]
        return theme.get("stt_idle_fg", FLOAT_UI_THEMES["light"]["stt_idle_fg"])

    def refresh_audio_stt_state(self):
        state = {"running": False, "job_count": 0}
        callback = getattr(self.packet, "get_audio_stt_state_callback", None)
        if callable(callback):
            try:
                candidate = callback()
                if isinstance(candidate, dict):
                    state.update(candidate)
            except Exception as e:
                print(f"Error getting STT state: {e}")

        running = bool(state.get("running"))
        self.transcribe_btn.config(
            fg="#C62828" if running else self._stt_idle_fg(),
            activeforeground="#8E0000" if running else "#0D47A1",
        )

    def refresh_follow_state(self):
        state = {"enabled": False, "history_count": 0}
        if callable(self.get_follow_state_callback):
            try:
                candidate = self.get_follow_state_callback()
                if isinstance(candidate, dict):
                    state.update(candidate)
            except Exception as e:
                print(f"Error getting follow state: {e}")

        enabled = bool(state.get("enabled"))
        history_count = int(state.get("history_count", 0) or 0)
        self.follow_btn.config(
            fg="#2E7D32" if enabled else "#C62828",
            activeforeground="#1B5E20" if enabled else "#8E0000",
        )
        self.follow_status_label.config(
            text=f"F{history_count}",
            fg="#2E7D32" if enabled else "#888",
        )

    def toggle_follow(self):
        if not callable(self.toggle_follow_callback):
            return
        try:
            self.toggle_follow_callback(window_instance=self)
        except Exception as e:
            print(f"Error toggling follow mode: {e}")
        self.refresh_follow_state()

    def set_file_label(self, text):
        """Sets the text of the filename label and stores path."""
        self.current_audio_path = text
        if self.win.winfo_exists():
            clean_text = os.path.basename(text) if text else ""
            if len(clean_text) > 15:
                clean_text = "..." + clean_text[-12:]
            self.file_label.config(
                text=clean_text,
                fg="blue" if text else "gray",
                cursor="hand2" if text else "",
            )

    def open_audio_file(self, event=None):
        """Opens the recording file with default system player."""
        if hasattr(self, "current_audio_path") and self.current_audio_path:
            # Sanitize: resolve to absolute path and verify it exists
            abs_path = os.path.abspath(self.current_audio_path)
            if os.path.exists(abs_path) and abs_path.endswith(
                (".wav", ".mp3", ".ogg", ".flac")
            ):
                try:
                    os.startfile(abs_path)
                    print(f"Opening audio file: {abs_path}")
                except Exception as e:
                    print(f"Error opening file: {e}")
            else:
                print(f"Invalid or non-existent audio path: {abs_path}")

    def append_text(self, text):
        """Appends text to the textbox safely."""
        if not text:
            return
        self.textbox.config(state=tk.NORMAL)
        self.textbox.insert(tk.END, f"\n\n[Live]: {text}")
        self.textbox.see(tk.END)
        # self.textbox.config(state=tk.DISABLED)

    def _update_pin_button(self):
        is_pinned = self.snap_history.is_pinned(self.packet)
        self.pin_btn.config(
            bg="#2E7D32" if is_pinned else "#C62828",
            activebackground="#1B5E20" if is_pinned else "#8E0000",
            relief=tk.FLAT,
        )

    def _close_pin_popup(self):
        if self.pin_popup and self.pin_popup.winfo_exists():
            self.pin_popup.destroy()
        self.pin_popup = None
        self.pin_listbox = None
        self.pin_item_menu = None
        self._pinned_entries_cache = []

    def _is_widget_inside_pin_popup(self, widget):
        if not widget or not self.pin_popup or not self.pin_popup.winfo_exists():
            return False
        try:
            current = widget
            while current is not None:
                if current == self.pin_popup:
                    return True
                current = current.master
        except Exception:
            return False
        return False

    def _handle_pin_popup_focus_out(self, event=None):
        if not self.pin_popup or not self.pin_popup.winfo_exists():
            return

        def _maybe_close():
            if not self.pin_popup or not self.pin_popup.winfo_exists():
                return
            focused_widget = self.pin_popup.focus_get()
            if self._is_widget_inside_pin_popup(focused_widget):
                return
            self._close_pin_popup()

        self.pin_popup.after(10, _maybe_close)

    def _hide_pin_popup_close_button(self):
        if not self.pin_popup or not self.pin_popup.winfo_exists():
            return
        try:
            self.pin_popup.protocol("WM_DELETE_WINDOW", self._close_pin_popup)
            if sys.platform == "win32":
                self.pin_popup.attributes("-toolwindow", True)
        except Exception as e:
            print(f"Error configuring pin popup titlebar: {e}")

    def toggle_current_pin(self):
        current_entry = self.snap_history.entry_from_packet(self.packet)
        if self.snap_history.is_pinned(self.packet):
            self.snap_history.unpin(current_entry["id"])
        else:
            self.snap_history.pin(self.packet)
        self._update_pin_button()

    def _toggle_current_pin_from_menu(self):
        self.toggle_current_pin()
        if self.pin_popup and self.pin_popup.winfo_exists():
            self._show_pin_popup()

    def _show_pin_popup(self):
        pins = self.snap_history.get_pins()
        self._close_pin_popup()

        self.pin_popup = tk.Toplevel(self.win)
        self.pin_popup.title("Pinned")
        self.pin_popup.transient(self.win)
        self.pin_popup.attributes("-topmost", True)
        self.pin_popup.resizable(False, False)
        self.pin_popup.configure(bg=self.theme["popup_bg"])
        self.pin_popup.bind("<Escape>", lambda event: self._close_pin_popup())
        self.pin_popup.bind("<FocusOut>", self._handle_pin_popup_focus_out)
        self.pin_popup.protocol("WM_DELETE_WINDOW", self._close_pin_popup)

        title_label = tk.Label(
            self.pin_popup,
            text="Pinned Floats",
            bg=self.theme["popup_bg"],
            fg=self.theme["popup_fg"],
            font=("Arial", 9, "bold"),
        )
        title_label.pack(fill=tk.X, padx=10, pady=(8, 4))

        body = tk.Frame(self.pin_popup, bg=self.theme["popup_bg"])
        body.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))

        if not pins:
            empty_label = tk.Label(
                body,
                text="Chưa có bản ghim nào.",
                bg=self.theme["popup_bg"],
                fg=self.theme["muted_fg"],
                font=("Arial", 9),
                padx=12,
                pady=12,
            )
            empty_label.pack()
        else:
            self._pinned_entries_cache = pins
            self.pin_listbox = tk.Listbox(
                body,
                width=42,
                height=min(10, len(pins)),
                activestyle="none",
                bg=self.theme["popup_bg"],
                fg=self.theme["popup_fg"],
                selectbackground=self.theme["popup_select_bg"],
                selectforeground=self.theme["popup_select_fg"],
                relief=tk.FLAT,
                highlightthickness=1,
                highlightbackground="#E2B4B4",
                font=("Arial", 9),
            )
            self.pin_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

            scrollbar = tk.Scrollbar(body, orient=tk.VERTICAL, command=self.pin_listbox.yview)
            scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
            self.pin_listbox.config(yscrollcommand=scrollbar.set)

            current_entry_id = self.snap_history.entry_from_packet(self.packet)["id"]
            selected_index = 0
            for index, item in enumerate(pins):
                self.pin_listbox.insert(tk.END, item["display_title"])
                if item.get("id") == current_entry_id:
                    selected_index = index
            self.pin_listbox.selection_set(selected_index)
            self.pin_listbox.activate(selected_index)

            self.pin_listbox.bind("<Double-Button-1>", self._open_selected_pin)
            self.pin_listbox.bind("<Return>", self._open_selected_pin)
            self.pin_listbox.bind("<Button-3>", self._show_pin_item_menu)

        button_x = self.pin_btn.winfo_rootx()
        button_y = self.pin_btn.winfo_rooty() + self.pin_btn.winfo_height()
        self.pin_popup.geometry(f"+{button_x-220}+{button_y+4}")
        self.pin_popup.after(0, self._hide_pin_popup_close_button)
        self.pin_popup.after(0, self.pin_popup.focus_set)

    def _get_selected_pin_entry(self):
        if not self.pin_listbox:
            return None
        selection = self.pin_listbox.curselection()
        if not selection:
            return None
        index = selection[0]
        if 0 <= index < len(self._pinned_entries_cache):
            return self._pinned_entries_cache[index]
        return None

    def _open_selected_pin(self, event=None):
        entry = self._get_selected_pin_entry()
        if not entry:
            return
        packet = self._entry_to_packet(entry)
        self._display_packet(packet)
        self._update_nav_buttons()
        self._update_pin_button()
        self._close_pin_popup()

    def _rename_selected_pin(self):
        entry = self._get_selected_pin_entry()
        if not entry:
            return
        current_title = entry.get("pin_title") or entry.get("display_title") or ""
        new_title = simpledialog.askstring(
            "Rename pin",
            "Tiêu đề pin mới. Để trống để quay về tiêu đề mặc định:",
            initialvalue=current_title,
            parent=self.pin_popup or self.win,
        )
        if new_title is None:
            return
        self.snap_history.rename_pin(entry["id"], new_title)
        self._show_pin_popup()
        self._update_pin_button()

    def _unpin_selected_item(self):
        entry = self._get_selected_pin_entry()
        if not entry:
            return
        self.snap_history.unpin(entry["id"])
        self._update_pin_button()
        self._show_pin_popup()

    def _show_pin_item_menu(self, event):
        if not self.pin_listbox:
            return
        index = self.pin_listbox.nearest(event.y)
        if index < 0 or index >= len(self._pinned_entries_cache):
            return
        self.pin_listbox.selection_clear(0, tk.END)
        self.pin_listbox.selection_set(index)
        self.pin_listbox.activate(index)

        self.pin_item_menu = tk.Menu(self.pin_popup, tearoff=0)
        self.pin_item_menu.add_command(label="Open", command=self._open_selected_pin)
        self.pin_item_menu.add_command(label="Rename Title", command=self._rename_selected_pin)
        self.pin_item_menu.add_command(label="Unpin", command=self._unpin_selected_item)
        self.pin_item_menu.tk_popup(event.x_root, event.y_root)

    # --- HÀM MỚI: XÂY DỰNG VÀ HIỂN THỊ MENU ---
    def build_context_menu(self):
        """Tạo menu chuột phải một cách chính xác."""
        self.context_menu = tk.Menu(self.win, tearoff=0)
        self.context_menu.add_command(
            label="Pin",
            command=self._toggle_current_pin_from_menu,
        )
        self.context_menu.add_command(
            label="Pinned List",
            command=self._show_pin_popup,
        )
        self.context_menu.add_separator()
        self.context_menu.add_command(
            label="Rerun (Tripple-left-click)", command=self.tripple_left_click_rerun
        )

        # <<< MENU CHAT - Hoạt động cho cả ảnh và text >>>
        if WORKSPACE_UI_AVAILABLE:
            self.context_menu.add_command(
                label="Continue Chat in Workspace", command=self.open_chat_ui
            )
        elif CHAT_UI_AVAILABLE:
            self.context_menu.add_command(
                label="Continue Chat", command=self.open_chat_ui
            )
        else:
            self.context_menu.add_command(
                label="Chat UI not available", state="disabled"
            )
        # <<< -------------------------------------------- >>>

        self.context_menu.add_separator()
        self.context_menu.add_command(
            label="Re run", command=self.tripple_left_click_rerun
        )
        self.context_menu.add_separator()
        self.context_menu.add_command(
            label=self._theme_menu_label(),
            command=self.toggle_theme,
        )
        self._style_context_menu()

    def _theme_menu_label(self):
        return "Switch to Light Mode" if self.theme_name == "dark" else "Switch to Dark Mode"

    def _style_context_menu(self):
        try:
            self.context_menu.configure(
                bg=self.theme["popup_bg"],
                fg=self.theme["popup_fg"],
                activebackground=self.theme["popup_select_bg"],
                activeforeground=self.theme["popup_select_fg"],
            )
        except tk.TclError:
            pass

    def _apply_theme(self):
        self.theme = FLOAT_UI_THEMES.get(self.theme_name, FLOAT_UI_THEMES["dark"])
        self.win.configure(bg=self.theme["window_bg"])
        self.header.configure(bg=self.theme["header_bg"])
        self.body.configure(bg=self.theme["window_bg"])
        self.textbox.configure(
            bg=self.theme["text_bg"],
            fg=self.theme["text_fg"],
            insertbackground=self.theme["text_fg"],
        )
        self._setup_tags(force=True)
        self.scrollbar.configure(
            bg=self.theme["scrollbar_bg"],
            activebackground=self.theme["active_bg"],
            troughcolor=self.theme["window_bg"],
        )
        for widget in (
            self.info_label,
            self.file_label,
            self.timer_label,
            self.follow_status_label,
            self.nav_counter_label,
            self.resizer_left,
            self.resizer_right,
        ):
            widget.configure(bg=self.theme["header_bg"])
        for widget in (
            self.close_btn,
            self.record_btn,
            self.pause_btn,
            self.transcribe_btn,
            self.follow_btn,
            self.pin_btn,
            self.nav_back_btn,
            self.nav_next_btn,
        ):
            widget.configure(bg=self.theme["header_bg"], activebackground=self.theme["active_bg"])
        self._style_context_menu()
        self.context_menu.entryconfigure(self.context_menu.index("end"), label=self._theme_menu_label())
        if getattr(self.textbox, "_md_mermaid_windows", None):
            self._clear_markdown_mermaid_overlays()
            self._parse_markdown()
        self.refresh_audio_stt_state()

    def toggle_theme(self):
        self.theme_name = "light" if self.theme_name == "dark" else "dark"
        self.config["theme"] = self.theme_name
        self._apply_theme()
        with FLOAT_WINDOW_LIST_LOCK:
            other_windows = [fw for fw in FLOAT_WINDOW_LIST if fw is not self]
        for fw in other_windows:
            try:
                if not fw.win.winfo_exists():
                    continue
                fw.theme_name = self.theme_name
                fw.config["theme"] = self.theme_name
                fw._apply_theme()
            except Exception as e:
                print(f"Error applying Float UI theme to another window: {e}")
        try:
            ConfigManager.save_config(
                self.win.winfo_x(),
                self.win.winfo_y(),
                self.win.winfo_width(),
                self.win.winfo_height(),
                hotkey=self.config.get("hotkey", ConfigManager.DEFAULT_CONFIG["hotkey"]),
                theme=self.theme_name,
            )
        except Exception as e:
            print(f"Error saving Float UI theme: {e}")

    def show_context_menu(self, event):
        """Hiển thị menu chuột phải tại vị trí con trỏ."""
        try:
            pin_label = "Unpin" if self.snap_history.is_pinned(self.packet) else "Pin"
            self.context_menu.entryconfigure(0, label=pin_label)
            self.context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.context_menu.grab_release()

    def open_chat_ui(self):
        """Escalate current FloatingWindow result to the reworked Chat Screen (Ctrl+Shift+Alt+X)."""
        cb = getattr(self.packet, "open_chat_screen_callback", None)
        if callable(cb):
            self.master.after(0, cb, self.packet)
            return
        print("Chat Screen callback not attached to packet.")

    # ----------------------------------------------------

    # --- HÀM MỚI ĐƯỢC THÊM VÀO ---
    def _update_info_label(self):
        """Helper method to format and set the info label text."""
        if not self.win.winfo_exists():
            return

        # Xử lý tên model và provider
        short_model_name = self.model_name.split("/")[-1] if self.model_name else "?"
        provider_name = self.model_name.split("/")[0] if "/" in (self.model_name or "") else "?"
        current_model_name = getattr(self, "current_model_name", self.model_name)
        short_current_model = (
            current_model_name.split("/")[-1] if current_model_name else "?"
        )

        # Lấy thông tin API key (fallback to provider)
        api_index = getattr(self.packet, "api_key_index", None)
        display_source = api_index if api_index and api_index != "?" else provider_name

        current_provider = (
            current_model_name.split("/")[0]
            if "/" in (current_model_name or "")
            else provider_name
        )
        if current_model_name != self.model_name:
            prov_suffix = f" ({current_provider})" if current_provider and current_provider != provider_name else ""
            info_text = (
                f"[{self.prompt_name}] result: {short_model_name} | {display_source} "
                f"| current: {short_current_model}{prov_suffix}"
            )
        else:
            info_text = f"[{self.prompt_name}] {short_model_name} | {display_source}"
        self.info_label.config(text=info_text)

    def set_current_model(self, model_name):
        """Update the model used by new actions without rewriting result metadata."""
        self.current_model_name = model_name or "Unknown"
        self._update_info_label()

    def _setup_tags(self, force=False):
        """Configure native Tk tags for source-preserving Markdown rendering."""
        if getattr(self.textbox, "_md_tags_ready", False) and not force:
            return
        try:
            base_font = tkfont.nametofont("TkDefaultFont")
            base_size = int(base_font.cget("size"))
            bold_font = base_font.copy()
            bold_font.configure(weight="bold")
            italic_font = base_font.copy()
            italic_font.configure(slant="italic")
            h1_font = base_font.copy()
            h1_font.configure(size=max(base_size + 6, 17), weight="bold")
            h2_font = base_font.copy()
            h2_font.configure(size=max(base_size + 4, 15), weight="bold")
            h3_font = base_font.copy()
            h3_font.configure(size=max(base_size + 2, 13), weight="bold")
            code_font = tkfont.Font(family="Consolas", size=base_size)
        except Exception:
            bold_font = ("Arial", 12, "bold")
            italic_font = ("Arial", 12, "italic")
            h1_font = ("Arial", 18, "bold")
            h2_font = ("Arial", 16, "bold")
            h3_font = ("Arial", 14, "bold")
            code_font = ("Consolas", 11)

        dark = getattr(self, "theme_name", "dark") == "dark"
        palette = {
            "accent": "#D16969" if dark else "#8B1A1A",
            "bold": "#569CD6" if dark else "#005A9C",
            "italic": "#CE9178" if dark else "#A31515",
            "code_bg": "#1E1E1E" if dark else "#F3F3F3",
            "code_fg": "#D4D4D4" if dark else "#202020",
            "inline_bg": "#303030" if dark else "#EEEEEE",
            "quote": "#A0A0A0" if dark else "#555555",
            "link": "#7FB4FF" if dark else "#005BBB",
            "table_bg": "#202020" if dark else "#F6F6F6",
            "hr": "#777777" if dark else "#888888",
        }
        self.textbox.tag_configure("bold", font=bold_font, foreground=palette["bold"])
        self.textbox.tag_configure("italic", font=italic_font, foreground=palette["italic"])
        self.textbox.tag_configure(
            "h1", font=h1_font, foreground=palette["accent"], spacing1=10, spacing3=5)
        self.textbox.tag_configure(
            "h2", font=h2_font, foreground=palette["accent"], spacing1=8, spacing3=4)
        self.textbox.tag_configure(
            "h3", font=h3_font, foreground=palette["accent"], spacing1=6, spacing3=3)
        self.textbox.tag_configure(
            "inline_code", font=code_font, background=palette["inline_bg"])
        self.textbox.tag_configure(
            "code_block", font=code_font, background=palette["code_bg"],
            foreground=palette["code_fg"], spacing1=5, spacing3=5,
            lmargin1=10, lmargin2=10)
        self.textbox.tag_configure(
            "blockquote", foreground=palette["quote"], lmargin1=12, lmargin2=12)
        self.textbox.tag_configure("list", lmargin1=12, lmargin2=24)
        self.textbox.tag_configure(
            "table", font=code_font, background=palette["table_bg"],
            lmargin1=6, lmargin2=6, spacing1=2, spacing3=2)
        self.textbox.tag_configure("hr", foreground=palette["hr"])
        self.textbox.tag_configure(
            "link", foreground=palette["link"], underline=True)
        self.textbox.tag_configure("hidden", elide=True)
        for frame in getattr(self.textbox, "_md_table_windows", ()):
            try:
                frame.configure(bg=palette["table_bg"])
            except tk.TclError:
                continue
            for child in frame.winfo_children():
                try:
                    if getattr(child, "_md_table_cell", False):
                        child.configure(
                            bg=palette["table_bg"],
                            fg=self.theme.get("text_fg", "#E6E6E6"),
                        )
                    else:
                        child.configure(
                            bg=self.theme.get("text_fg", "#E6E6E6"),
                        )
                except tk.TclError:
                    continue
        self.textbox._md_tags_ready = True
        if not hasattr(self.textbox, "_md_has_tags"):
            self.textbox._md_has_tags = False

    def _setup_markdown_mutation_tracking(self):
        """Track source edits on the Tk owner thread and rebuild stale overlays."""
        try:
            self.textbox.edit_modified(False)
            self.textbox.bind("<<Modified>>", self._on_markdown_source_modified, add="+")
        except tk.TclError:
            pass

    def _on_markdown_source_modified(self, _event=None):
        try:
            if not self.textbox.edit_modified():
                return
            self.textbox.edit_modified(False)
        except tk.TclError:
            return
        self._markdown_source_changed()

    def _markdown_source_changed(self):
        """Invalidate stale overlay metadata immediately, then debounce one parse."""
        self._clear_markdown_table_overlays()
        self._clear_markdown_mermaid_overlays()
        self._parse_markdown()

    def _parse_markdown(self):
        """Debounce one pure-Python parse for the latest immutable snapshot."""
        timer = getattr(self.textbox, "_md_timer", None)
        if timer is not None:
            try:
                self.win.after_cancel(timer)
            except Exception:
                pass
        self._markdown_revision = getattr(self, "_markdown_revision", 0) + 1
        revision = self._markdown_revision
        snapshot = self.textbox.get("1.0", "end-1c")
        self.textbox._md_timer = self.win.after(
            60, self._do_parse_markdown, revision, snapshot)

    def _text_needs_markdown(self, text):
        return parse_markdown(text or "").has_formatting

    def _do_parse_markdown(self, revision=None, snapshot=None):
        """Parse exactly one immutable snapshot and apply only if still current."""
        if not self.textbox.winfo_exists():
            return
        if revision is None:
            revision = getattr(self, "_markdown_revision", 0)
        if snapshot is None:
            snapshot = self.textbox.get("1.0", "end-1c")
        if revision != getattr(self, "_markdown_revision", revision):
            return
        if self.textbox.get("1.0", "end-1c") != snapshot:
            return
        self.textbox._md_timer = None
        document = parse_markdown(snapshot)
        self._apply_markdown_document(revision, snapshot, document)

    def _apply_markdown_document(self, revision, snapshot, document):
        """Apply precomputed source ranges without mutating the Text content."""
        if revision != getattr(self, "_markdown_revision", revision):
            return False
        if not self.textbox.winfo_exists():
            return False
        if self.textbox.get("1.0", "end-1c") != snapshot:
            return False

        self._setup_tags()
        selection = tuple(self.textbox.tag_ranges("sel"))
        view = self.textbox.yview()
        for tag in self._markdown_tags:
            self.textbox.tag_remove(tag, "1.0", tk.END)

        tag_for_kind = {
            "h1": "h1",
            "h2": "h2",
            "h3": "h3",
            "bold": "bold",
            "italic": "italic",
            "inline_code": "inline_code",
            "code_block": "code_block",
            "blockquote": "blockquote",
            "ordered_list": "list",
            "unordered_list": "list",
            "table": "table",
            "hr": "hr",
            "link": "link",
        }
        for span in document.format_spans:
            tag = tag_for_kind.get(span.kind)
            if tag is not None and span.end > span.start:
                self.textbox.tag_add(
                    tag,
                    f"1.0 + {span.start} chars",
                    f"1.0 + {span.end} chars",
                )
            for marker_start, marker_end in span.marker_ranges:
                if marker_end > marker_start:
                    self.textbox.tag_add(
                        "hidden",
                        f"1.0 + {marker_start} chars",
                        f"1.0 + {marker_end} chars",
                    )

        self._render_markdown_table_overlays(document)
        self._render_markdown_mermaid_overlays(document, revision, snapshot)
        self.textbox._md_has_tags = document.has_formatting
        if selection:
            self.textbox.tag_remove("sel", "1.0", tk.END)
            for index in range(0, len(selection), 2):
                self.textbox.tag_add("sel", selection[index], selection[index + 1])
        if view:
            try:
                self.textbox.yview_moveto(view[0])
            except tk.TclError:
                pass
        return True

    def _clear_markdown_table_overlays(self):
        for frame in getattr(self.textbox, "_md_table_windows", ()):
            try:
                frame.destroy()
            except tk.TclError:
                pass
        self.textbox._md_table_windows = []

    def _mermaid_state(self):
        if not hasattr(self, "_mermaid_owner"):
            self._mermaid_owner = f"float-{id(self):x}"
        if not hasattr(self, "_mermaid_service"):
            self._mermaid_service = get_shared_mermaid_renderer()
        if not hasattr(self, "_mermaid_pending"):
            self._mermaid_pending = {}
        if not hasattr(self.textbox, "_md_mermaid_windows"):
            self.textbox._md_mermaid_windows = []
        if not getattr(self, "_mermaid_destroy_bound", False):
            try:
                self.win.bind("<Destroy>", self._on_mermaid_destroy, add="+")
                self._mermaid_destroy_bound = True
            except tk.TclError:
                pass
        return self._mermaid_service

    def _on_mermaid_destroy(self, event):
        if event.widget is self.win:
            self._detach_mermaid_renderer()

    def _clear_markdown_mermaid_overlays(self):
        for frame in getattr(self.textbox, "_md_mermaid_windows", ()):
            try:
                frame.destroy()
            except tk.TclError:
                pass
        self.textbox._md_mermaid_windows = []
        if hasattr(self, "_mermaid_pending"):
            self._mermaid_pending.clear()

    @staticmethod
    def _mermaid_diagram_from_span(snapshot, span):
        block = snapshot[span.start:span.end]
        lines = block.splitlines()
        if len(lines) < 3 or len(span.marker_ranges) < 2:
            return None
        return "\n".join(lines[1:-1])

    def _render_markdown_mermaid_overlays(self, document, revision, snapshot):
        self._clear_markdown_mermaid_overlays()
        spans = [
            span for span in document.of_kind("code_block")
            if str(span.value or "").casefold() == "mermaid"
        ]
        if not spans:
            return
        service = self._mermaid_state()
        for span in spans:
            diagram = self._mermaid_diagram_from_span(snapshot, span)
            start_index = f"1.0 + {span.start} chars"
            bbox = self.textbox.bbox(start_index)
            frame = tk.Frame(
                self.textbox,
                bg=self.theme.get("text_bg", "#181818"),
                bd=1,
                relief=tk.SOLID,
            )
            frame._md_source_start = span.start
            frame._mermaid_span = (span.start, span.end)
            frame._mermaid_preview_visible = False
            frame._mermaid_photo = None
            frame._mermaid_error_text = ""
            if bbox:
                x, y, _width, _height = bbox
                frame.place(x=x, y=y)
            self.textbox._md_mermaid_windows.append(frame)
            if diagram is None:
                self._show_mermaid_error(frame, "Incomplete Mermaid fence")
                continue
            token = {
                "revision": revision,
                "source": diagram,
                "theme": getattr(self, "theme_name", "dark"),
                "span": (span.start, span.end),
                "block_source": snapshot[span.start:span.end],
                "renderer_version": MERMAID_VERSION,
            }
            frame._mermaid_token = token
            self._show_mermaid_pending(frame)
            request_id = service.submit(
                self._mermaid_owner,
                diagram,
                token["theme"],
                token=token,
            )
            self._mermaid_pending[request_id] = frame
        self._ensure_mermaid_poll()

    def _show_mermaid_pending(self, frame):
        for child in frame.winfo_children():
            child.destroy()
        tk.Label(
            frame,
            text="Rendering Mermaid preview...",
            bg=self.theme.get("text_bg", "#181818"),
            fg=self.theme.get("muted_fg", "#A0A0A0"),
            padx=6,
            pady=2,
        ).pack(side=tk.LEFT)

    def _show_mermaid_error(self, frame, message):
        for child in frame.winfo_children():
            child.destroy()
        frame._mermaid_preview_visible = False
        frame._mermaid_photo = None
        frame._mermaid_error_text = str(message or "Mermaid render failed")
        tk.Label(
            frame,
            text=frame._mermaid_error_text,
            bg=self.theme.get("text_bg", "#181818"),
            fg=self.theme.get("muted_fg", "#A0A0A0"),
            padx=6,
            pady=2,
        ).pack(side=tk.LEFT)
        tk.Button(
            frame,
            text="Retry Preview",
            command=lambda target=frame: self._retry_mermaid_frame(target),
            padx=5,
            pady=0,
        ).pack(side=tk.LEFT, padx=4)

    def _show_mermaid_source(self, frame):
        for child in frame.winfo_children():
            child.destroy()
        frame._mermaid_preview_visible = False
        tk.Button(
            frame,
            text="Preview Mermaid",
            command=lambda target=frame: self._retry_mermaid_frame(target),
            padx=5,
            pady=0,
        ).pack(side=tk.LEFT)

    def _show_mermaid_png(self, frame, completion):
        for child in frame.winfo_children():
            child.destroy()
        encoded = base64.b64encode(completion.png or b"").decode("ascii")
        try:
            photo = tk.PhotoImage(master=self.win, data=encoded)
        except tk.TclError as exc:
            self._show_mermaid_error(frame, f"Preview image failed: {exc}")
            return
        frame._mermaid_photo = photo
        frame._mermaid_preview_visible = True
        tk.Label(
            frame,
            image=photo,
            bg=self.theme.get("text_bg", "#181818"),
            bd=0,
        ).pack(side=tk.TOP)
        tk.Button(
            frame,
            text="Source",
            command=lambda target=frame: self._show_mermaid_source(target),
            padx=5,
            pady=0,
        ).pack(side=tk.TOP, anchor="e", pady=(2, 0))

    def _retry_mermaid_frame(self, frame):
        token = getattr(frame, "_mermaid_token", None)
        if not isinstance(token, dict):
            return
        service = self._mermaid_state()
        self._show_mermaid_pending(frame)
        request_id = service.submit(
            self._mermaid_owner,
            token["source"],
            token["theme"],
            token=token,
        )
        self._mermaid_pending[request_id] = frame
        self._ensure_mermaid_poll()

    def _ensure_mermaid_poll(self):
        if not getattr(self, "_mermaid_pending", None):
            return
        job = getattr(self, "_mermaid_poll_job", None)
        if job is not None:
            return
        try:
            self._mermaid_poll_job = self.win.after(50, self._poll_mermaid_results)
        except tk.TclError:
            self._mermaid_poll_job = None

    def _mermaid_completion_is_current(self, frame, token):
        if not isinstance(token, dict):
            return False
        if not frame.winfo_exists():
            return False
        if token.get("revision") != getattr(self, "_markdown_revision", None):
            return False
        if token.get("theme") != getattr(self, "theme_name", "dark"):
            return False
        if token.get("renderer_version") != MERMAID_VERSION:
            return False
        start, end = token.get("span", (None, None))
        if start is None or end is None:
            return False
        current_block = self.textbox.get(
            f"1.0 + {start} chars",
            f"1.0 + {end} chars",
        )
        return current_block == token.get("block_source")

    def _poll_mermaid_results(self):
        self._mermaid_poll_job = None
        service = getattr(self, "_mermaid_service", None)
        owner = getattr(self, "_mermaid_owner", None)
        if service is None or owner is None:
            return
        for completion in service.poll(owner):
            frame = self._mermaid_pending.pop(completion.request_id, None)
            if frame is None:
                continue
            token = completion.token
            if not self._mermaid_completion_is_current(frame, token):
                continue
            if completion.ok and completion.png:
                self._show_mermaid_png(frame, completion)
            else:
                self._show_mermaid_error(frame, completion.error or "Mermaid render failed")
        if self._mermaid_pending:
            self._ensure_mermaid_poll()

    def _refresh_markdown_mermaid_overlays(self):
        for frame in getattr(self.textbox, "_md_mermaid_windows", ()):
            start = getattr(frame, "_md_source_start", None)
            if start is None:
                continue
            bbox = self.textbox.bbox(f"1.0 + {start} chars")
            if not bbox:
                frame.place_forget()
                continue
            x, y, _width, _height = bbox
            frame.place(x=x, y=y)
            frame.lift()

    def _detach_mermaid_renderer(self):
        job = getattr(self, "_mermaid_poll_job", None)
        if job is not None:
            try:
                self.win.after_cancel(job)
            except tk.TclError:
                pass
            self._mermaid_poll_job = None
        service = getattr(self, "_mermaid_service", None)
        owner = getattr(self, "_mermaid_owner", None)
        if service is not None and owner is not None:
            service.detach(owner)
        if hasattr(self, "_mermaid_pending"):
            self._mermaid_pending.clear()
        self._clear_markdown_mermaid_overlays()

    def _render_markdown_table_overlays(self, document):
        """Overlay native table grids without inserting widgets into Text indices."""
        self._clear_markdown_table_overlays()
        table_spans = document.of_kind("table")
        if not table_spans:
            return

        self.textbox.update_idletasks()
        table_font = self.textbox.tag_cget("table", "font")
        dark = getattr(self, "theme_name", "dark") == "dark"
        bg = "#202020" if dark else "#F6F6F6"
        fg = self.theme.get("text_fg", "#E6E6E6")

        for span in table_spans:
            table = span.value
            rows = getattr(table, "rows", ())
            alignments = getattr(table, "alignments", ())
            if not rows:
                continue
            start_index = f"1.0 + {span.start} chars"
            bbox = self.textbox.bbox(start_index)
            frame = tk.Frame(
                self.textbox,
                bg=bg,
                bd=0,
                highlightthickness=0,
                takefocus=0,
            )
            column_count = max(len(row) for row in rows)
            for row_index, row in enumerate(rows):
                grid_row = row_index if row_index == 0 else row_index + 1
                for column_index, cell_text in enumerate(row):
                    alignment = (
                        alignments[column_index]
                        if column_index < len(alignments)
                        else "left"
                    )
                    anchor = {"left": "w", "center": "center", "right": "e"}[alignment]
                    cell = tk.Label(
                        frame,
                        text=cell_text,
                        bg=bg,
                        fg=fg,
                        font=table_font,
                        anchor=anchor,
                        justify=alignment,
                        padx=5,
                        pady=0,
                        bd=0,
                        takefocus=0,
                    )
                    cell._md_table_cell = True
                    cell._md_source_range = table.cell_ranges[row_index][column_index]
                    cell._md_cell_text = cell_text
                    cell.grid(
                        row=grid_row,
                        column=column_index,
                        sticky="ew",
                    )
                    cell.bind(
                        "<ButtonPress-1>",
                        lambda event, target=cell: self._on_markdown_table_press(event, target),
                    )
                    cell.bind("<B1-Motion>", self._on_markdown_table_drag)
                    cell.bind("<ButtonRelease-1>", self._on_markdown_table_release)
                frame.grid_rowconfigure(grid_row, weight=0)
                if row_index == 0:
                    separator = tk.Frame(frame, bg=fg, height=1, bd=0)
                    separator.grid(
                        row=1,
                        column=0,
                        columnspan=column_count,
                        sticky="ew",
                        pady=4,
                    )
                    frame.grid_rowconfigure(1, weight=0)
            for column_index in range(column_count):
                frame.grid_columnconfigure(column_index, weight=1)
            frame.update_idletasks()
            frame._md_source_start = span.start
            if bbox:
                x, y, _width, _height = bbox
                frame.place(x=x, y=y)
                frame.lift()
            self.textbox._md_table_windows.append(frame)

    @staticmethod
    def _markdown_grapheme_boundaries(text):
        boundaries = [0]
        for index in range(1, len(text)):
            if unicodedata.combining(text[index]) == 0:
                boundaries.append(index)
        boundaries.append(len(text))
        return tuple(boundaries)

    def _markdown_table_cell_offset(self, cell, local_x):
        start, end = cell._md_source_range
        text = cell._md_cell_text
        if not text or end <= start:
            return start

        try:
            font = tkfont.Font(root=self.win, font=cell.cget("font"))
            padx = int(float(cell.cget("padx") or 0))
        except Exception:
            font = tkfont.Font(root=self.win, family="Consolas", size=11)
            padx = 0

        text_width = font.measure(text)
        anchor = cell.cget("anchor")
        width = max(cell.winfo_width(), text_width)
        if anchor == "e":
            text_left = max(padx, width - padx - text_width)
        elif anchor == "center":
            text_left = max(0, (width - text_width) / 2)
        else:
            text_left = padx

        position = float(local_x) - text_left
        boundaries = self._markdown_grapheme_boundaries(text)
        if position <= 0:
            return start
        if position >= text_width:
            return end

        best = boundaries[0]
        best_distance = abs(position - font.measure(text[:best]))
        for boundary in boundaries[1:]:
            distance = abs(position - font.measure(text[:boundary]))
            if distance < best_distance:
                best = boundary
                best_distance = distance
        return min(end, start + best)

    def _markdown_table_cell_from_root(self, root_x, root_y):
        for frame in getattr(self.textbox, "_md_table_windows", ()):
            try:
                if not frame.winfo_ismapped():
                    continue
                for widget in frame.winfo_children():
                    if not getattr(widget, "_md_table_cell", False):
                        continue
                    left = widget.winfo_rootx()
                    top = widget.winfo_rooty()
                    right = left + widget.winfo_width()
                    bottom = top + widget.winfo_height()
                    if left <= root_x < right and top <= root_y < bottom:
                        return widget
            except tk.TclError:
                continue
        return None

    def _on_markdown_table_press(self, event, cell):
        offset = self._markdown_table_cell_offset(cell, event.x)
        self.textbox.focus_set()
        self.textbox.tag_remove("sel", "1.0", tk.END)
        self.textbox.mark_set("insert", f"1.0 + {offset} chars")
        self._markdown_table_drag_anchor = offset
        return "break"

    def _on_markdown_table_drag(self, event):
        anchor = getattr(self, "_markdown_table_drag_anchor", None)
        if anchor is None:
            return "break"
        root_x = event.widget.winfo_rootx() + event.x
        root_y = event.widget.winfo_rooty() + event.y
        cell = self._markdown_table_cell_from_root(root_x, root_y)
        if cell is None:
            return "break"
        local_x = root_x - cell.winfo_rootx()
        offset = self._markdown_table_cell_offset(cell, local_x)
        first, last = sorted((anchor, offset))
        self.textbox.tag_remove("sel", "1.0", tk.END)
        if last > first:
            self.textbox.tag_add(
                "sel",
                f"1.0 + {first} chars",
                f"1.0 + {last} chars",
            )
        self.textbox.mark_set("insert", f"1.0 + {offset} chars")
        return "break"

    def _on_markdown_table_release(self, event):
        self._on_markdown_table_drag(event)
        self._markdown_table_drag_anchor = None
        return "break"

    def _refresh_markdown_table_overlays(self):
        for frame in getattr(self.textbox, "_md_table_windows", ()):
            start = getattr(frame, "_md_source_start", None)
            if start is None:
                continue
            bbox = self.textbox.bbox(f"1.0 + {start} chars")
            if not bbox:
                frame.place_forget()
                continue
            x, y, _width, _height = bbox
            frame.place(x=x, y=y)
            frame.lift()

    def _on_text_scroll(self, first, last):
        self.scrollbar.set(first, last)
        try:
            self.win.after_idle(self._refresh_markdown_table_overlays)
            self.win.after_idle(self._refresh_markdown_mermaid_overlays)
        except tk.TclError:
            pass

    # --- ADD CTRL+N HANDLER ---
    def _save_prompt_to_toml(self, key, new_value):
        """Save a prompt value to prompts.toml."""
        return fix_prompt_change(
            config_path=MAIN_CONFIG_FILE,
            key=key,
            new_value=new_value,
        )

    def handle_ctrl_n(self, event=None):
        """Save the current FixPrompt textbox text to prompt_fix_grammar."""
        if not self.win.winfo_exists():
            return

        try:
            new_prompt_value = self.textbox.get("1.0", "end-1c")

            if not new_prompt_value.strip():
                print("Textbox is empty. Not updating FixPrompt.")
                return

            print("Ctrl+N pressed. Saving FixPrompt to config.yaml.")

            success = self._save_prompt_to_toml(
                key="prompt_fix_grammar",
                new_value=new_prompt_value,
            )

            if success:
                original_bg = self.textbox.cget("bg")
                self.textbox.config(bg="lightgreen")
                self.win.after(
                    500,
                    lambda: self.textbox.config(bg=original_bg)
                    if self.win.winfo_exists()
                    else None,
                )
            else:
                print("prompt_fix_grammar update in config.yaml failed (see previous errors).")
                original_bg = self.textbox.cget("bg")
                self.textbox.config(bg="salmon")
                self.win.after(
                    1000,
                    lambda: self.textbox.config(bg=original_bg)
                    if self.win.winfo_exists()
                    else None,
                )

        except Exception as e:
            print(f"Error in handle_ctrl_n: {e}")

        return "break"  # Prevent default behavior (like inserting 'n')

    # ... (Các phương thức khác: update_ans, start_move, do_move, ..., close, double_right_click giữ nguyên) ...
    def update_ans(self, packet: DataPacket):
        """Updates the content and associated data from a DataPacket object."""
        if not self.win.winfo_exists():
            return

        # Cập nhật dữ liệu từ các thuộc tính của packet
        self.ans = packet.ans
        self.image_path = packet.image_path
        self.original_timestamp_str = packet.original_timestamp_str
        self.rerun_prompt_callback = packet.rerun_prompt_callback
        self.model_name = packet.model_name
        self.prompt_name = packet.prompt_name
        self.packet = packet  # Quan trọng: cập nhật reference packet để _update_info_label lấy được data mới
        self.record_audio_callback = (
            packet.record_audio_callback
        )  # Cập nhật callback mới nếu có

        self._update_info_label()  # Cập nhật label với thông tin mới

        self.textbox.config(state=tk.NORMAL)
        self.textbox.delete("1.0", tk.END)
        self.textbox.insert(tk.END, self.ans)
        try:
            self.textbox.edit_modified(False)
        except tk.TclError:
            pass
        self._markdown_source_changed()
        # self.textbox.config(state=tk.DISABLED) # Bỏ comment nếu muốn text chỉ đọc

        # --- Snap History: push new entry ---
        if not getattr(packet, 'skip_history', False):
            self.snap_history.push(packet)
        self._update_nav_buttons()
        self._update_pin_button()
        self.transcribe_callback = packet.transcribe_callback
        self.select_audio_files_callback = getattr(packet, "select_audio_files_callback", None)
        self.toggle_follow_callback = getattr(packet, "toggle_follow_callback", None)
        self.get_follow_state_callback = getattr(packet, "get_follow_state_callback", None)
        self.get_audio_stt_state_callback = getattr(
            packet, "get_audio_stt_state_callback", None
        )
        self.refresh_follow_state()
        self.refresh_audio_stt_state()

        if not self.visible:
            self.toggle_visibility()
        else:
            self.win.lift()
        print(
            f"FloatingWindow content updated for: {os.path.basename(self.image_path)}"
        )

    # --- Snap History Navigation Methods ---
    def _nav_back(self):
        """Navigate to previous snap entry."""
        entry = self.snap_history.go_back()
        if entry:
            packet = self._entry_to_packet(entry)
            self._display_packet(packet)
            self._update_nav_buttons()

    def _nav_next(self):
        """Navigate to next snap entry."""
        entry = self.snap_history.go_next()
        if entry:
            packet = self._entry_to_packet(entry)
            self._display_packet(packet)
            self._update_nav_buttons()

    def _entry_to_packet(self, entry: dict) -> DataPacket:
        """Convert a saved history dict to a DataPacket with current callbacks."""
        return DataPacket(
            ans=entry.get("ans", ""),
            image_path=entry.get("image_path", ""),
            original_timestamp_str=entry.get("timestamp", ""),
            model_name=entry.get("model_name", "Unknown"),
            prompt_name=entry.get("prompt_name", "Unknown"),
            api_key_index=entry.get("api_key_index", "?"),
            api_key_mask=entry.get("api_key_mask", "????"),
            # Fallback to current packet's callbacks
            rerun_prompt_callback=getattr(self.packet, "rerun_prompt_callback", None),
            record_audio_callback=getattr(self.packet, "record_audio_callback", None),
            transcribe_callback=getattr(self.packet, "transcribe_callback", None),
            select_audio_files_callback=getattr(self.packet, "select_audio_files_callback", None),
            get_audio_duration_callback=getattr(self.packet, "get_audio_duration_callback", None),
            pause_audio_callback=getattr(self.packet, "pause_audio_callback", None),
            toggle_follow_callback=getattr(self.packet, "toggle_follow_callback", None),
            get_follow_state_callback=getattr(self.packet, "get_follow_state_callback", None),
            get_audio_stt_state_callback=getattr(self.packet, "get_audio_stt_state_callback", None),
        )

    def _display_packet(self, packet: DataPacket):
        """Display a historical packet WITHOUT adding to history."""
        if not self.win.winfo_exists():
            return
        self.ans = packet.ans
        self.image_path = packet.image_path
        self.original_timestamp_str = packet.original_timestamp_str
        self.rerun_prompt_callback = packet.rerun_prompt_callback
        self.model_name = packet.model_name
        self.prompt_name = packet.prompt_name
        self.packet = packet
        self.record_audio_callback = packet.record_audio_callback
        self.transcribe_callback = packet.transcribe_callback
        self.select_audio_files_callback = getattr(packet, "select_audio_files_callback", None)
        self.toggle_follow_callback = getattr(packet, "toggle_follow_callback", None)
        self.get_follow_state_callback = getattr(packet, "get_follow_state_callback", None)
        self.get_audio_stt_state_callback = getattr(
            packet, "get_audio_stt_state_callback", None
        )

        self._update_info_label()
        self.textbox.config(state=tk.NORMAL)
        self.textbox.delete("1.0", tk.END)
        self.textbox.insert(tk.END, self.ans)
        try:
            self.textbox.edit_modified(False)
        except tk.TclError:
            pass
        self._markdown_source_changed()
        self._update_pin_button()
        self.refresh_follow_state()
        self.refresh_audio_stt_state()
        self.win.lift()

    def _update_nav_buttons(self):
        """Update Back/Next button states and counter label."""
        if not self.win.winfo_exists():
            return
        self.nav_back_btn.config(
            state="normal" if self.snap_history.can_go_back else "disabled",
            fg="#333" if self.snap_history.can_go_back else "#bbb",
        )
        self.nav_next_btn.config(
            state="normal" if self.snap_history.can_go_next else "disabled",
            fg="#333" if self.snap_history.can_go_next else "#bbb",
        )
        self.nav_counter_label.config(text=self.snap_history.position_text)

    # --- Drag and Resize Methods (Giữ nguyên) ---
    def start_move(self, event):
        """
        Bắt đầu quá trình kéo: Tạo cửa sổ ma và ẩn cửa sổ thật.
        """
        # Nếu đã có cửa sổ ma (trường hợp hiếm), hủy nó đi
        if self.ghost_window:
            self.ghost_window.destroy()

        # Tính toán độ lệch giữa vị trí click và góc trên bên trái của cửa sổ
        self.offset_x = event.x
        self.offset_y = event.y

        # Tạo cửa sổ ma
        self.ghost_window = tk.Toplevel(self.master)
        self.ghost_window.overrideredirect(True)  # Không có viền, thanh tiêu đề
        self.ghost_window.attributes("-alpha", 0.5)  # Bán trong suốt
        self.ghost_window.config(
            bg="skyblue", relief="solid", borderwidth=2
        )  # Một khung viền đơn giản

        # Đặt vị trí và kích thước của cửa sổ ma giống hệt cửa sổ thật
        x, y = self.win.winfo_x(), self.win.winfo_y()
        w, h = self.win.winfo_width(), self.win.winfo_height()
        self.ghost_window.geometry(f"{w}x{h}+{x}+{y}")

        # Quan trọng: Ẩn cửa sổ thật đi
        self.win.withdraw()

    def do_move(self, event):
        """
        Trong khi kéo: Chỉ di chuyển cửa sổ ma siêu nhẹ.
        """
        if not self.ghost_window:
            return

        # Tính vị trí mới dựa trên vị trí chuột và độ lệch ban đầu
        new_x = event.x_root - self.offset_x
        new_y = event.y_root - self.offset_y
        self.ghost_window.geometry(f"+{new_x}+{new_y}")

    def end_move(self, event):
        """
        Khi thả chuột: Hủy cửa sổ ma, di chuyển và hiển thị lại cửa sổ thật.
        """
        if not self.ghost_window:
            return

        # Lấy vị trí cuối cùng của cửa sổ ma
        final_x = self.ghost_window.winfo_x()
        final_y = self.ghost_window.winfo_y()

        # Hủy cửa sổ ma
        self.ghost_window.destroy()
        self.ghost_window = None

        # Di chuyển cửa sổ thật đến vị trí cuối cùng (chỉ 1 lần)
        self.win.geometry(f"+{final_x}+{final_y}")

        # Hiển thị lại cửa sổ thật
        self.win.deiconify()
        self.win.lift()

    def start_resize_right(self, event):
        self._resize_right_start_x = event.x_root
        self._resize_right_start_y = event.y_root
        self._orig_width = self.win.winfo_width()
        self._orig_height = self.win.winfo_height()

    def do_resize_right(self, event):
        if not self.win.winfo_exists():
            return
        dx = event.x_root - self._resize_right_start_x
        dy = event.y_root - self._resize_right_start_y
        new_w = max(150, self._orig_width + dx)
        new_h = max(80, self._orig_height + dy)  # Kích thước tối thiểu
        # max_h = self.master.winfo_screenheight() - 50; new_h = min(new_h, max_h) # Giới hạn chiều cao max nếu cần
        self.win.geometry(f"{new_w}x{new_h}")
        # Không cần place lại resizer vì anchor="se" và "sw" tự xử lý

    def start_resize_left(self, event):
        self._resize_left_start_x = event.x_root
        self._resize_left_start_y = event.y_root
        self._orig_width_left = self.win.winfo_width()
        self._orig_height_left = self.win.winfo_height()
        self._orig_win_x = self.win.winfo_x()

    def do_resize_left(self, event):
        if not self.win.winfo_exists():
            return
        dx = self._resize_left_start_x - event.x_root  # Ngược lại cho resize trái
        dy = event.y_root - self._resize_left_start_y
        new_w = max(150, self._orig_width_left + dx)
        new_h = max(80, self._orig_height_left + dy)
        # max_h = self.master.winfo_screenheight() - 50; new_h = min(new_h, max_h)
        # Tính toán vị trí x mới để cạnh trái di chuyển theo chuột
        new_x = self._orig_win_x - (new_w - self._orig_width_left)
        self.win.geometry(f"{new_w}x{new_h}+{new_x}+{self.win.winfo_y()}")
        # Không cần place lại resizer

    def _subscribe_corner(self):
        master = getattr(self, "master", None)
        root = master._root() if master is not None else None
        bridge = getattr(root, "_corner_bridge", None)
        if bridge is not None:
            if not getattr(self, "_corner_destroy_bound", False):
                self.win.bind("<Destroy>", self._on_corner_destroy, add="+")
                self._corner_destroy_bound = True
            self._corner_bridge = bridge
            try:
                bridge.register(self, lambda event: self.toggle_visibility(),
                                alive=self.win.winfo_exists,
                                topology=self._clamp_corner_topology)
            except Exception:
                self._unsubscribe_corner()
                raise

    def _clamp_corner_topology(self, event):
        bridge = self._corner_bridge
        def current():
            return (self._corner_bridge is bridge and self.win.winfo_exists()
                    and bridge._current(event, bridge._epoch))
        if current():
            clamp_native_window(self.win, event.topology, current)

    def _on_corner_destroy(self, event):
        if event.widget is self.win:
            self._unsubscribe_corner()

    def _unsubscribe_corner(self):
        bridge = getattr(self, "_corner_bridge", None)
        if bridge is not None:
            bridge.unregister(self)
            self._corner_bridge = None

    def toggle_visibility(self):
        if not self.win.winfo_exists():
            return
        if self.visible:
            self.win.withdraw()
            self.visible = False
            print("FloatingWindow hidden.")
        else:
            self.win.deiconify()
            self.win.lift()
            self.visible = True
            print("FloatingWindow shown.")

    # --- Close and Double-Click Logic ---
    def close(self, event=None):
        self._cancel_timer_loop()
        self._detach_mermaid_renderer()
        if not self.win.winfo_exists():
            self._unsubscribe_corner()
            return
        print(f"Closing FloatingWindow for: {os.path.basename(self.image_path)}")

        # Lưu config trước khi hủy cửa sổ
        try:
            x, y = self.win.winfo_x(), self.win.winfo_y()
            width, height = self.win.winfo_width(), self.win.winfo_height()
            # Chỉ lưu nếu kích thước hợp lệ
            if width >= 50 and height >= 50:
                # Lấy hotkey hiện tại từ config đã load để lưu lại
                current_hotkey = self.config.get(
                    "hotkey", ConfigManager.DEFAULT_CONFIG["hotkey"]
                )
                ConfigManager.save_config(x, y, width, height, hotkey=current_hotkey)
        except Exception as e:
            print(f"Error saving config on close: {e}")

        self._close_pin_popup()

        # Hủy cửa sổ
        try:
            self.snap_history.flush()
        except Exception as e:
            print(f"Error flushing snap history: {e}")
        try:
            self.win.destroy()
        finally:
            if not _window_may_be_alive(self):
                self._unsubscribe_corner()

        # Xóa khỏi danh sách global
        global FLOAT_WINDOW_LIST
        with FLOAT_WINDOW_LIST_LOCK:
            try:
                if self in FLOAT_WINDOW_LIST:
                    FLOAT_WINDOW_LIST.remove(self)
            except ValueError:
                pass  # Bỏ qua nếu không tìm thấy (đã bị xóa?)
        print(f"FloatingWindow closed. Remaining windows: {len(FLOAT_WINDOW_LIST)}")

    def tripple_left_click_rerun(self, event=None):
        """Handles double-right-click or menu selection: Triggers the rerun callback."""
        if not self.win.winfo_exists():
            return
            
        if event and hasattr(event, "widget"):
            # Ignore triple clicks on the header and its children (buttons)
            widget_path = str(event.widget)
            header_path = str(self.header)
            if widget_path == header_path or widget_path.startswith(header_path + "."):
                return "break"

        print(f"Rerun requested for prompt: {self.prompt_name}")
        if self.rerun_prompt_callback and callable(self.rerun_prompt_callback):
            try:
                self.rerun_prompt_callback(self.image_path, self.original_timestamp_str)
            except Exception as e:
                print(f"Error executing rerun_prompt_callback: {e}")
        else:
            print("Warning: rerun_prompt_callback is not set or not callable.")
            
        return "break"


def _window_may_be_alive(window):
    if window is None or not hasattr(window, "win"):
        return False
    try:
        return bool(window.win.winfo_exists())
    except Exception:
        return True


def snapshot_live_windows():
    """UI-thread only; never query Tk while holding the registry lock."""
    with FLOAT_WINDOW_LIST_LOCK:
        windows = list(FLOAT_WINDOW_LIST)
    dead = [window for window in windows if not _window_may_be_alive(window)]
    with FLOAT_WINDOW_LIST_LOCK:
        FLOAT_WINDOW_LIST[:] = [w for w in FLOAT_WINDOW_LIST if w not in dead]
        return list(FLOAT_WINDOW_LIST)


def close_registered_window(window):
    """Keep failed live victims registered; close outside the lock."""
    try:
        window.close()
    except Exception as exc:
        print(f"Error closing floating window: {exc}")
    if _window_may_be_alive(window):
        return False
    with FLOAT_WINDOW_LIST_LOCK:
        if window in FLOAT_WINDOW_LIST:
            FLOAT_WINDOW_LIST.remove(window)
    return True


def reserve_capacity(limit=MAX_OPEN_FLOAT_WINDOWS):
    while True:
        windows = snapshot_live_windows()
        if len(windows) < limit:
            return True
        if not close_registered_window(windows[0]):
            print("Floating window cap reached; oldest window could not be closed.")
            return False


def show_floating_window(master_root, packet: DataPacket):
    if not isinstance(master_root, tk.Tk) and not isinstance(master_root, tk.Toplevel):
        print("CRITICAL ERROR: master_root is not a valid Tk instance in show_floating_window.")
        return
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Floating window lifecycle requires the UI thread")
    global _window_request_active
    _pending_window_requests.append((master_root, packet))
    if _window_request_active:
        return
    _window_request_active = True
    first_error = None
    try:
        while _pending_window_requests:
            root, queued_packet = _pending_window_requests.popleft()
            try:
                # Real Tk roots expose winfo_exists; synthetic test roots may not.
                exists = getattr(root, "winfo_exists", None)
                if exists is not None:
                    try:
                        alive = exists()
                    except tk.TclError as exc:
                        raise RuntimeError("Floating window root is no longer live") from exc
                    if not alive:
                        raise RuntimeError("Floating window root is no longer live")
                _show_one_window(root, queued_packet)
            except Exception as exc:
                print(f"Error processing floating window request: {exc}")
                if first_error is None:
                    first_error = exc
    finally:
        _window_request_active = False
    if first_error is not None:
        raise first_error


def _show_one_window(master_root, packet):
    windows = snapshot_live_windows()
    if windows and not packet.create_new:
        try:
            windows[-1].update_ans(packet)
            return
        except Exception as exc:
            print(f"Error updating primary window: {exc}. Attempting to create new.")
    if reserve_capacity():
        try:
            FloatingWindow(master_root, packet)
        except Exception as exc:
            print(f"Error creating floating window: {exc}")
