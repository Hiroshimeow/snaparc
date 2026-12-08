"""Independent root-owned Sticky Notes surface."""
import ctypes
from ctypes import wintypes
import tkinter as tk
from src.platform.corner_placement import clamp_native_window


class NativeFocus:
    def __init__(self):
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user.GetAncestor.restype = wintypes.HWND
        self.user.GetForegroundWindow.restype = wintypes.HWND
        self.user.SetForegroundWindow.argtypes = [wintypes.HWND]
        self.user.SetForegroundWindow.restype = wintypes.BOOL

    def is_foreground(self, window):
        own = self.user.GetAncestor(window.winfo_id(), 2)
        foreground = self.user.GetForegroundWindow()
        return bool(own and foreground and own == self.user.GetAncestor(foreground, 2))

    def request(self, window):
        own = self.user.GetAncestor(window.winfo_id(), 2)
        return bool(own and self.user.SetForegroundWindow(own))


class StickyNotes:
    def __init__(self, root, controller, bridge, *, focus=None, stt=None):
        self.controller = controller
        self.bridge = bridge
        self.stt = stt
        self.focus = focus if focus is not None else NativeFocus()
        self.closed = False
        self._closing = False
        self._unregistered = False
        self.window = tk.Toplevel(root)
        self.window.withdraw()
        try:
            self.window.title("Sticky Notes")
            metadata = self.controller.metadata
            if metadata is None:
                self.window.geometry("400x200")
            else:
                self.window.geometry(
                    f"{metadata['width']}x{metadata['height']}"
                    f"{metadata['x']:+d}{metadata['y']:+d}"
                )
            self.window.bind("<Configure>", self._geometry_changed, add="+")
            self.header = tk.Frame(self.window, bg="#262626")
            self.header.pack(fill="x")
            self.status = tk.StringVar(master=self.window, value="Notes")
            tk.Label(self.header, textvariable=self.status, bg="#262626", fg="#E6E6E6").pack(side="left")
            tk.Button(self.header, text="X", command=self.hide).pack(side="right")
            tk.Button(self.header, text="Pin", command=self.pin).pack(side="right")
            self.record_button = tk.Button(
                self.header,
                text="Record",
                state="normal" if self.stt is not None else "disabled",
                command=self.record,
            )
            self.record_button.pack(side="right")
            self.editor = tk.Text(self.window, undo=True, wrap="word", bg="#181818", fg="#E6E6E6")
            self.editor.pack(fill="both", expand=True)
            self._load_editor()
            self.editor.bind("<<Modified>>", self._modified)
            self.window.protocol("WM_DELETE_WINDOW", self.hide)
            bridge.register(self, self._corner, alive=self.alive, kind="note_enter", topology=self._topology)
        except Exception:
            bridge.unregister(self)
            self.window.destroy()
            raise

    def alive(self):
        return not self.closed and not self._closing and bool(self.window.winfo_exists())

    def _active(self):
        doc = self.controller.document
        return next(n for n in [doc["draft"], *doc["archive"]]
                    if n["id"] == (doc["active_id"] or doc["draft"]["id"]))

    def _load_editor(self):
        self.editor.delete("1.0", "end")
        self.editor.insert("1.0", self._active()["text"])
        self.editor.edit_reset()
        self.editor.edit_modified(False)

    def _sync(self):
        self.controller.edit(self.editor.get("1.0", "end-1c"))

    def _modified(self, event=None):
        if self.alive() and self.editor.edit_modified():
            self.editor.edit_modified(False)
            try:
                self._sync()
            except Exception as exc:
                self.status.set(str(exc))

    def _topology(self, event):
        if self.alive():
            clamp_native_window(self.window, event.topology, self.alive)

    def _geometry_changed(self, event=None):
        if not self.alive() or self.controller.metadata is None:
            return
        try:
            self.controller.update_metadata(
                x=self.window.winfo_x(),
                y=self.window.winfo_y(),
                width=self.window.winfo_width(),
                height=self.window.winfo_height(),
            )
        except Exception as exc:
            self.status.set(str(exc))

    def _corner(self, event):
        if not self.alive():
            return
        if self.window.state() != "withdrawn" and self.focus.is_foreground(self.window):
            self.hide()
        else:
            self.window.deiconify()
            self.window.lift()
            self.focus.request(self.window)

    def hide(self):
        if not self.alive():
            return False
        try:
            self._sync()
            if not self.controller.flush():
                raise RuntimeError("Save failed; retry before hiding")
        except Exception as exc:
            self.status.set(str(exc))
            return False
        self.window.withdraw()
        return True

    def pin(self):
        if not self.alive():
            return
        try:
            self._sync()
            self.controller.pin(self._active()["id"])
        except Exception as exc:
            self.status.set(str(exc))

    def record(self):
        if not self.alive() or self.stt is None:
            return False
        try:
            return bool(self.stt.toggle_recording(self._active()["id"]))
        except Exception as exc:
            self.status.set(str(exc))
            return False

    def _shutdown_error(self, exc):
        try:
            self.status.set(str(exc))
        except Exception:
            pass
        return False

    def close(self):
        if self.closed:
            return True
        if not self._closing:
            try:
                if not self.controller.closed:
                    self._sync()
                    # Lock input before irreversible admission closure.
                    self.editor.configure(state="disabled")
                    if self.editor.cget("state") != "disabled":
                        raise RuntimeError("Cannot lock Notes editor; retry")
                self._closing = True
                if not self.controller.close():
                    raise RuntimeError("Notes shutdown incomplete; retry")
            except Exception as exc:
                if not self.controller.closed:
                    self._closing = False
                    try:
                        if self.editor.cget("state") != "normal":
                            self.editor.configure(state="normal")
                    except Exception as restore_error:
                        return self._shutdown_error(restore_error)
                return self._shutdown_error(exc)
        try:
            if not self.controller.close():
                raise RuntimeError("Notes writer shutdown incomplete; retry")
            if not self._unregistered:
                self.bridge.unregister(self)
                self._unregistered = True
            if self.window.winfo_exists():
                # Drop the Python Variable while the Tcl interpreter is still alive.
                # Otherwise a later GC (possibly off the Tk thread) can call
                # Variable.__del__ after the root has been destroyed.
                self.status = None
                self.window.destroy()
            if self.window.winfo_exists():
                raise RuntimeError("Notes window destruction incomplete; retry")
        except Exception as exc:
            return self._shutdown_error(exc)
        self.closed = True
        return True
