"""Owner-thread Win32 recovery controls for an unavailable Tk event route.

No close is retried by a timer or by the message pump. Only an explicit Retry
button event calls the supplied close verifier. A native-host failure is an
explicit failure of both UI routes, never a successful or safely-held exit.
"""
import ctypes
from ctypes import wintypes as W
import os
import threading


class NativeRecoveryUnavailable(RuntimeError):
    """The independent native event route could not be maintained."""


class _Win32:
    def __init__(self):
        self.u = ctypes.WinDLL("user32", use_last_error=True)
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateWindowExW": ([W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                W.HWND, W.HMENU, W.HINSTANCE, ctypes.c_void_p], W.HWND),
            "DefWindowProcW": ([W.HWND, W.UINT, W.WPARAM, W.LPARAM], ctypes.c_ssize_t),
            "GetMessageW": ([ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT], ctypes.c_int),
            "TranslateMessage": ([ctypes.POINTER(W.MSG)], W.BOOL),
            "DispatchMessageW": ([ctypes.POINTER(W.MSG)], ctypes.c_ssize_t),
            "SystemParametersInfoW": ([W.UINT, W.UINT, ctypes.c_void_p, W.UINT], W.BOOL),
            "GetParent": ([W.HWND], W.HWND),
            "GetDlgCtrlID": ([W.HWND], ctypes.c_int),
            "PostMessageW": ([W.HWND, W.UINT, W.WPARAM, W.LPARAM], W.BOOL),
            "GetClientRect": ([W.HWND, ctypes.POINTER(W.RECT)], W.BOOL),
            "GetClassNameW": ([W.HWND, W.LPWSTR, ctypes.c_int], ctypes.c_int),
            "GetWindowThreadProcessId": ([W.HWND, ctypes.POINTER(W.DWORD)], W.DWORD),
            "IsWindow": ([W.HWND], W.BOOL),
            "IsWindowVisible": ([W.HWND], W.BOOL),
            "IsWindowEnabled": ([W.HWND], W.BOOL),
            "EnableWindow": ([W.HWND, W.BOOL], W.BOOL),
            "ShowWindow": ([W.HWND, ctypes.c_int], W.BOOL),
            "SetWindowTextW": ([W.HWND, W.LPCWSTR], W.BOOL),
            "GetWindowTextLengthW": ([W.HWND], ctypes.c_int),
            "GetWindowTextW": ([W.HWND, W.LPWSTR, ctypes.c_int], ctypes.c_int),
            "DestroyWindow": ([W.HWND], W.BOOL),
            "UnregisterClassW": ([W.LPCWSTR, W.HINSTANCE], W.BOOL),
        }
        for name, (args, result) in signatures.items():
            function = getattr(self.u, name)
            function.argtypes, function.restype = args, result
        self.k.GetModuleHandleW.argtypes = [W.LPCWSTR]
        self.k.GetModuleHandleW.restype = W.HINSTANCE
        self.k.GetCurrentThreadId.argtypes = []
        self.k.GetCurrentThreadId.restype = W.DWORD

    @staticmethod
    def error(operation):
        return OSError(ctypes.get_last_error(), operation + " failed")

    def register(self, name, callback):
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

        class WNDCLASSW(ctypes.Structure):
            _fields_ = [
                ("style", W.UINT), ("lpfnWndProc", callback_type),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", W.HINSTANCE), ("hIcon", W.HICON),
                ("hCursor", W.HANDLE), ("hbrBackground", W.HBRUSH),
                ("lpszMenuName", W.LPCWSTR), ("lpszClassName", W.LPCWSTR),
            ]
        proc = callback_type(callback)
        instance = self.k.GetModuleHandleW(None)
        if not instance:
            raise self.error("GetModuleHandleW")
        definition = WNDCLASSW()
        definition.lpfnWndProc, definition.hInstance = proc, instance
        definition.hbrBackground, definition.lpszClassName = 6, name
        self.u.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        self.u.RegisterClassW.restype = W.ATOM
        if not self.u.RegisterClassW(ctypes.byref(definition)):
            raise self.error("RegisterClassW")
        # Keep the ctypes trampoline alive until verified class removal.
        return {"name": name, "instance": instance, "callback": proc}

    def create_host(self, registration):
        area = W.RECT()
        if not self.u.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0):
            raise self.error("SystemParametersInfoW")
        width, height = min(540, area.right - area.left), min(260, area.bottom - area.top)
        if width < 320 or height < 200:
            raise NativeRecoveryUnavailable("Display work area cannot fit recovery controls")
        hwnd = self.u.CreateWindowExW(
            0x00000088, registration["name"], "Sticky Notes recovery", 0x00CA0000,
            area.right - width, area.bottom - height, width, height,
            None, None, registration["instance"], None)
        if not hwnd:
            raise self.error("CreateWindowExW recovery")
        return hwnd

    def client_size(self, hwnd):
        rectangle = W.RECT()
        if not self.u.GetClientRect(hwnd, ctypes.byref(rectangle)):
            raise self.error("GetClientRect")
        return rectangle.right - rectangle.left, rectangle.bottom - rectangle.top

    def create_text(self, hwnd, text):
        width, height = self.client_size(hwnd)
        control = self.u.CreateWindowExW(
            0, "EDIT", text, 0x50A00844, 16, 12, width - 32, height - 76,
            hwnd, None, None, None)
        if not control:
            raise self.error("CreateWindowExW recovery text")
        return control

    def create_button(self, hwnd, control_id):
        _, height = self.client_size(hwnd)
        control = self.u.CreateWindowExW(
            0, "BUTTON", "Retry exit", 0x50010000, 16, height - 48, 140, 32,
            hwnd, control_id, None, None)
        if not control:
            raise self.error("CreateWindowExW recovery button")
        return control

    def is_window(self, hwnd):
        return bool(hwnd and self.u.IsWindow(hwnd))

    def owned(self, hwnd, registration):
        process = W.DWORD()
        thread = self.u.GetWindowThreadProcessId(hwnd, ctypes.byref(process))
        name = ctypes.create_unicode_buffer(256)
        length = self.u.GetClassNameW(hwnd, name, len(name))
        return (thread == self.k.GetCurrentThreadId() and process.value == os.getpid()
                and length > 0 and name.value == registration["name"])

    def children_owned(self, hwnd, text, button):
        return (self.is_window(text) and self.is_window(button)
                and self.u.GetParent(text) == hwnd and self.u.GetParent(button) == hwnd
                and self.u.GetDlgCtrlID(button) == NativeNotesRecovery.RETRY_ID)

    def wake(self, hwnd):
        if not self.u.PostMessageW(hwnd, 0x8031, 0, 0):
            raise self.error("PostMessageW recovery wake")

    def text(self, hwnd, value):
        value = value.replace("\r\n", "\n").replace("\n", "\r\n")
        if not self.u.SetWindowTextW(hwnd, value):
            raise self.error("SetWindowTextW")
        buffer = ctypes.create_unicode_buffer(self.u.GetWindowTextLengthW(hwnd) + 1)
        self.u.GetWindowTextW(hwnd, buffer, len(buffer))
        if buffer.value != value:
            raise NativeRecoveryUnavailable("Native recovery text verification failed")

    def show(self, hwnd, button):
        self.u.ShowWindow(hwnd, 4)  # Show without activating or changing focus.
        if not self.u.IsWindowVisible(hwnd) or not self.u.IsWindowVisible(button):
            raise NativeRecoveryUnavailable("Native recovery controls are not visible")

    def enable(self, hwnd, enabled):
        self.u.EnableWindow(hwnd, enabled)
        if bool(self.u.IsWindowEnabled(hwnd)) != enabled:
            raise NativeRecoveryUnavailable("Native recovery button state is unverified")

    def get_message(self, hwnd):
        message = W.MSG()
        result = self.u.GetMessageW(ctypes.byref(message), hwnd, 0, 0)
        return result, message

    def dispatch(self, message):
        self.u.TranslateMessage(ctypes.byref(message))
        self.u.DispatchMessageW(ctypes.byref(message))

    def default(self, hwnd, message, wparam, lparam):
        return self.u.DefWindowProcW(hwnd, message, wparam, lparam)

    def destroy(self, hwnd):
        if not self.u.DestroyWindow(hwnd) or self.u.IsWindow(hwnd):
            raise NativeRecoveryUnavailable("Native recovery window destruction is unverified")

    def unregister(self, registration):
        if not self.u.UnregisterClassW(registration["name"], registration["instance"]):
            raise self.error("UnregisterClassW recovery")


class NativeNotesRecovery:
    WM_CLOSE = 0x0010
    WM_DESTROY = 0x0002
    WM_COMMAND = 0x0111
    RETRY_ID = 101

    def __init__(self, *, api=None):
        self.owner = threading.get_ident()
        self.api = api
        self.registration = None
        self.hwnd = self.text_hwnd = self.button_hwnd = None
        self.published = False
        self.closed = False
        self.notes_close_verified = False
        self.quit_requested = False
        self._retry_requested = False
        self._callback_error = None
        self._waiting_message = False

    def _assert_owner(self):
        if threading.get_ident() != self.owner:
            raise NativeRecoveryUnavailable("Native recovery requires its UI owner thread")

    def _window_proc(self, hwnd, message, wparam, lparam):
        # No application/Tk callback may cross the ctypes callback boundary.
        try:
            self._assert_owner()
            if message == self.WM_CLOSE:
                return 0
            if message == self.WM_COMMAND:
                if (hwnd == self.hwnd and self.button_hwnd
                        and (int(wparam) & 0xFFFF) == self.RETRY_ID
                        and ((int(wparam) >> 16) & 0xFFFF) == 0
                        and int(lparam) == self.button_hwnd):
                    self._retry_requested = True
                    if self._waiting_message:
                        self.api.wake(self.hwnd)
                return 0
            if message == self.WM_DESTROY:
                return 0
            return self.api.default(hwnd, message, wparam, lparam)
        except BaseException as error:
            self._callback_error = error
            return 0

    def _check_callback(self):
        self._assert_owner()
        if self._callback_error is not None:
            raise NativeRecoveryUnavailable("Native recovery window callback failed") from self._callback_error

    def _check_native(self):
        self._check_callback()
        if not self.api.is_window(self.hwnd) or not self.api.owned(self.hwnd, self.registration):
            raise NativeRecoveryUnavailable("Native recovery window ownership was lost")
        if self.button_hwnd is not None and not self.api.children_owned(
                self.hwnd, self.text_hwnd, self.button_hwnd):
            raise NativeRecoveryUnavailable("Native recovery controls are no longer owned")

    def _publish(self, detail):
        self._assert_owner()
        if self.registration is not None or self.hwnd is not None:
            raise NativeRecoveryUnavailable("An incomplete native recovery host remains owned")
        if self.api is None:
            self.api = _Win32()
        self.registration = self.api.register(
            f"SnapArcNotesRecovery_{os.getpid()}_{id(self):x}", self._window_proc)
        self.hwnd = self.api.create_host(self.registration)
        self._check_native()
        self.text_hwnd = self.api.create_text(self.hwnd, "")
        self._check_native()
        self.button_hwnd = self.api.create_button(self.hwnd, self.RETRY_ID)
        self._check_native()
        self.api.text(self.text_hwnd,
            "Notes could not close safely. Your notes are being kept open.\n"
            "Retry saving and closing.\n\n" + detail)
        self.api.enable(self.button_hwnd, True)
        self.api.show(self.hwnd, self.button_hwnd)
        self._check_native()
        self.published = True

    def _finish(self):
        self._check_native()
        if not self.notes_close_verified:
            raise NativeRecoveryUnavailable("Notes close has not been verified")
        self.api.destroy(self.hwnd)
        self._check_callback()
        if self.api.is_window(self.hwnd):
            raise NativeRecoveryUnavailable("Native recovery window is still live")
        self.api.unregister(self.registration)
        self._check_callback()
        self.registration = None
        self.hwnd = self.text_hwnd = self.button_hwnd = None
        self.closed = True

    def wait(self, retry, *, detail):
        self._assert_owner()
        if self.closed or self.published:
            raise NativeRecoveryUnavailable("Native recovery waits cannot be reused")
        try:
            self._publish(detail)
            while True:
                self._check_native()
                try:
                    self._waiting_message = True
                    result, message = self.api.get_message(self.hwnd)
                except KeyboardInterrupt:
                    self._check_native()
                    continue
                finally:
                    self._waiting_message = False
                self._check_native()
                if result == -1:
                    raise NativeRecoveryUnavailable("Native recovery GetMessageW failed")
                if result == 0:
                    # A thread quit request is not evidence that Notes closed.
                    # It is consumed once; the next GetMessage blocks for an event.
                    self.quit_requested = True
                    continue
                try:
                    self.api.dispatch(message)
                except KeyboardInterrupt:
                    self._check_native()
                    continue
                self._check_native()
                if not self._retry_requested:
                    continue
                self._retry_requested = False
                self.api.enable(self.button_hwnd, False)
                try:
                    if not self.notes_close_verified:
                        try:
                            self.notes_close_verified = retry() is True
                        except BaseException as error:
                            self.api.text(self.text_hwnd,
                                "Notes are still open. Retry exit did not finish.\n\n" + str(error))
                    if self.notes_close_verified:
                        try:
                            self._finish()
                        except Exception:
                            # Retain a surviving host for an explicit cleanup retry.
                            if not self.api.is_window(self.hwnd):
                                raise
                            self.api.text(self.text_hwnd,
                                "Notes closed safely, but recovery controls could not close.\n"
                                "Retry exit to finish cleanup.")
                        else:
                            return True
                finally:
                    if not self.closed and self.api.is_window(self.button_hwnd):
                        self.api.enable(self.button_hwnd, True)
        except NativeRecoveryUnavailable:
            raise
        except BaseException as error:
            raise NativeRecoveryUnavailable(
                "Native Notes recovery is unavailable; exit is not authorized") from error
