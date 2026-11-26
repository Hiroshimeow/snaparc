"""Protected UI dispatch regression tests using actual main.py methods.

Extract only the methods under test to avoid main-module startup, global
configuration, tray registration and live providers. Owner-thread callbacks
are pumped on the test main thread. The real radial service and guard are used.
"""
import ast
from src.services.float_audio_service import FloatAudioOutputSink

import queue
import threading
import types
from pathlib import Path
import pytest
from src.gui import FloatingWindow as fw
from src.core.memory_guard import MemoryGuard
from src.utils.DataPacket import DataPacket
from src.services.radial_plugin_service import RadialPluginSpec, RadialPluginResult, RadialPluginService

class Root:
    def __init__(self):
        self.q = queue.Queue()
    def after(self, delay, cb, *args):
        self.q.put((cb, args))
    def pump(self):
        cb, args = self.q.get(timeout=2)
        cb(*args)

def start(fn):
    out = {}
    def run():
        try:
            out["value"] = fn()
        except Exception as exc:
            out["error"] = exc
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, out

def finish(t):
    t.join(2)
    assert not t.is_alive()

def app_for(App):
    app = App.__new__(App)
    app.root = Root()
    app.run_flag = 0
    app.icon = types.SimpleNamespace(icon=None)
    app.animator = types.SimpleNamespace(current_icon=None)
    app.recorder = types.SimpleNamespace(get_duration=lambda:0)
    for n in ("toggle_audio_recording", "capture_transcribe_snapshot", "select_audio_files_for_stt", "toggle_pause_recording", "toggle_follow_mode", "_get_follow_state", "_get_audio_stt_state", "_process_clipboard_on_main_thread"):
        setattr(app,n,lambda *a,**kw:None)
    app.model_client = types.SimpleNamespace(model="offline", provider="offline", get_prompt=lambda *a,**kw:"synthetic prompt", set_prompt_type=lambda key:None)
    return app

def test_radial_real_worker_owner_and_stats(app_class, tmp_path):
    app, ns = app_class
    a = app_for(app)
    owner = threading.get_ident()
    events = []
    class Guard(MemoryGuard):
        def enforce_window_cap(self, windows):
            events.append(("cap", threading.get_ident()))
            super().enforce_window_cap(windows)
            return {"active_windows": 3, "closed_windows": 2}
        def prune_screenshots_dir(self, path):
            events.append(("prune", threading.get_ident()))
            return 4
    a.memory_guard = Guard()
    a.screenshots_dir = tmp_path
    a._snapshot_clipboard_payload = lambda:None
    spec = RadialPluginSpec(id="synthetic", name="Boost", action="run_memory_cleanup")
    svc = RadialPluginService(repo_root=tmp_path,yaml_path=tmp_path/"plugins.yaml",stc_json_path=tmp_path/"config.yaml",param_store_path=tmp_path/"params.json")
    svc.get_plugin = lambda _:spec
    svc.register_builtin_action(spec.action, a._radial_action_memory_cleanup)
    a.radial_plugin_service = svc
    results = []
    a._handle_radial_plugin_result = results.append
    a._execute_radial_plugin_with_params(spec,(0,0),[],{})
    a.root.pump()
    if not results:
        a.root.pump()
    assert results[0].ok, results[0].error
    assert events[0] == ("cap",owner)
    assert events[1][0] == "prune" and events[1][1] != owner
    assert "`3`" in results[0].markdown and "`2`" in results[0].markdown and "`4`" in results[0].markdown

def test_radial_rejection_does_not_prune(app_class, tmp_path):
    app, ns = app_class
    a = app_for(app)
    a.root = None
    a.screenshots_dir = tmp_path
    calls = []
    a.memory_guard = types.SimpleNamespace(enforce_window_cap=lambda w: calls.append("cap"),prune_screenshots_dir=lambda p: calls.append("prune"))
    spec = RadialPluginSpec(id="synthetic",name="Boost",action="run_memory_cleanup")
    t,out = start(lambda:a._radial_action_memory_cleanup({},spec))
    finish(t)
    assert isinstance(out.get("error"), RuntimeError)
    assert not calls

def test_fixprompt_tray_full_operation_on_owner(app_class, monkeypatch):
    app, ns = app_class
    a = app_for(app)
    owner = threading.get_ident()
    events = []
    packets = []
    def show(root, packet):
        assert threading.get_ident() == owner
        packets.append(packet)
        events.append("show")
    monkeypatch.setitem(ns,"show_floating_window",show)
    def get_prompt(*args,**kwargs):
        assert threading.get_ident() == owner
        events.append("load")
        return "synthetic prompt"
    def set_prompt(key):
        assert threading.get_ident() == owner
        events.append(key)
    a.model_client.get_prompt = get_prompt
    a.model_client.set_prompt_type = set_prompt
    icon = object()
    t,out = start(lambda:a.set_prompt_type("prompt_fix_grammar",icon,fix_prompt_key=1))
    t.join(.05)
    if t.is_alive():
        a.root.pump()
    finish(t)
    assert "error" not in out, out
    assert events == ["load","show","prompt_fix_grammar"]
    assert len(packets) == 1
    p = packets[0]
    assert (p.ans,p.model_name,p.prompt_name,p.create_new,p.skip_history) == ("synthetic prompt","offline","Fix Prompt",True,True)
    assert callable(p.rerun_prompt_callback) and callable(p.record_audio_callback)
    assert a.current_icon is icon and a.animator.current_icon is icon and a.icon.icon is icon

def test_pending_timeout_never_runs_late(app_class, monkeypatch):
    app, ns = app_class
    a = app_for(app)
    monkeypatch.setitem(ns,"UI_DISPATCH_TIMEOUT_SECONDS",.02)
    calls=[]
    t,out=start(lambda:a._run_on_ui_thread(lambda:calls.append("late")))
    finish(t)
    assert out == {"value":False}
    a.root.pump()
    assert calls == []

def test_running_timeout_is_explicit_in_flight(app_class, monkeypatch):
    app, ns = app_class
    a = app_for(app)
    monkeypatch.setitem(ns,"UI_DISPATCH_TIMEOUT_SECONDS",.1)
    calls=[]
    entered=threading.Event()
    release=threading.Event()
    def cb():
        calls.append(threading.get_ident())
        entered.set()
        assert release.wait(2)
        return True
    t,out=start(lambda:a._run_on_ui_thread(cb))
    def unblock():
        assert entered.wait(2)
        t.join(1)
        release.set()
    helper=threading.Thread(target=unblock,daemon=True)
    helper.start()
    a.root.pump()
    finish(t)
    finish(helper)
    assert isinstance(out.get("error"),TimeoutError)
    assert "in flight" in str(out["error"])
    assert calls == [threading.get_ident()]

def test_bridge_inline_error_and_missing_root(app_class):
    app,ns=app_class
    a=app_for(app)
    assert a._run_on_ui_thread(lambda:"inline")=="inline"
    t,out=start(lambda:a._run_on_ui_thread(lambda:(_ for _ in ()).throw(ValueError("boom"))))
    a.root.pump()
    finish(t)
    assert isinstance(out.get("error"),ValueError)
    a.root=None
    t,out=start(lambda:a._run_on_ui_thread(lambda:True))
    finish(t)
    assert out=={"value":False}


def _build_app():
    source_path = Path(__file__).resolve().parents[1] / "main.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8-sig"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ScreenshotApp")
    names = {"_run_on_ui_thread", "_radial_action_memory_cleanup",
             "set_prompt_type", "_execute_radial_plugin_with_params"}
    ns = {"threading": threading, "DataPacket": DataPacket,
          "RadialPluginSpec": RadialPluginSpec, "RadialPluginResult": RadialPluginResult,
          "FLOAT_WINDOW_LIST": fw.FLOAT_WINDOW_LIST,
          "show_floating_window": fw.show_floating_window,
          "UI_DISPATCH_TIMEOUT_SECONDS": 1.0}
    for node in cls.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            exec(compile(ast.Module(body=[node], type_ignores=[]),
                         str(source_path), "exec"), ns)
    return type("SyntheticApp", (), {name: ns[name] for name in names}), ns

@pytest.fixture
def app_class():
    return _build_app()

def app():
    cls, ns = _build_app()
    instance = app_for(cls)
    ns["UI_DISPATCH_TIMEOUT_SECONDS"] = 0.05
    return instance, ns

worker = start

class EnqueueThenRaise(Root):
    def after(self, delay, cb, *args):
        super().after(delay,cb,*args)
        raise RuntimeError("enqueue then fail")

def test_enqueue_then_raise_never_executes():
    a,ns=app()
    a.root=EnqueueThenRaise()
    calls=[]
    t,out=worker(lambda:a._run_on_ui_thread(lambda:calls.append(1)))
    finish(t)
    assert out=={"value":False}
    a.root.pump()
    assert not calls

def test_completed_callback_followed_by_after_error_preserves_result():
    a,ns=app()
    calls=[]
    completed=threading.Event()
    class LateRaise(Root):
        def after(self, delay, cb, *args):
            super().after(delay,cb,*args)
            assert completed.wait(2)
            raise RuntimeError("after acknowledged late")
    a.root=LateRaise()
    def callback():
        calls.append(threading.get_ident())
        completed.set()
        return "completed"
    t,out=worker(lambda:a._run_on_ui_thread(callback))
    a.root.pump()
    finish(t)
    assert out=={"value":"completed"}
    assert calls==[threading.get_ident()]

def test_pending_fix_prompt_cancellation_keeps_model_and_icon():
    a,ns=app()
    old=object()
    a.current_icon=a.animator.current_icon=a.icon.icon=old
    calls=[]
    a.model_client.get_prompt=lambda *args,**kw:calls.append("load")
    a.model_client.set_prompt_type=lambda *args:calls.append("set")
    ns["show_floating_window"]=lambda *args:calls.append("show")
    t,out=worker(lambda:a.set_prompt_type("prompt_fix_grammar",object(),fix_prompt_key=1))
    finish(t)
    assert isinstance(out.get("error"),RuntimeError)
    a.root.pump()
    assert calls==[]
    assert a.current_icon is old and a.animator.current_icon is old and a.icon.icon is old

def test_real_guard_stats_exact_victims_and_prune(tmp_path):
    a,ns=app()
    guard=MemoryGuard(max_float_windows=6,max_screenshot_files=2)
    a.memory_guard=guard
    a.screenshots_dir=tmp_path
    files=[tmp_path/f"{n}.png" for n in range(4)]
    import os
    for i,p in enumerate(files):
        p.write_bytes(b"synthetic")
        os.utime(p,(1000000000+i,1000000000+i))
    owner=threading.get_ident()
    closed=[]
    class Window:
        def __init__(self,n):
            self.n=n
            self.alive=True
            self.win=types.SimpleNamespace(winfo_exists=lambda:self.alive)
        def close(self):
            assert threading.get_ident()==owner
            self.alive=False
            closed.append(self.n)
    prior=fw.FLOAT_WINDOW_LIST[:]
    assert not prior
    windows=[Window(n) for n in range(8)]
    fw.FLOAT_WINDOW_LIST[:]=windows
    try:
        spec=RadialPluginSpec(id="synthetic",name="Boost",action="run_memory_cleanup")
        t,out=worker(lambda:a._radial_action_memory_cleanup({},spec))
        a.root.pump()
        finish(t)
        assert "error" not in out, out
        res=out["value"]
        assert res.ok
        assert "`6`" in res.markdown and res.markdown.count("`2`")==2
        assert closed==[0,1]
        assert fw.FLOAT_WINDOW_LIST==windows[2:]
        assert sorted(p.name for p in tmp_path.glob("*.png"))==["2.png","3.png"]
    finally:
        fw.FLOAT_WINDOW_LIST[:]=prior

def test_stt_sink_timeout_prevents_late_append_and_propagates_error():
    a,ns=app()
    calls=[]
    window=types.SimpleNamespace(append_text=lambda text:calls.append(text))
    sink=FloatAudioOutputSink(lambda:window,lambda:None,dispatch_fn=a._run_on_ui_thread)
    t,out=worker(lambda:sink.append_text("cancelled"))
    finish(t)
    assert out=={"value":False}
    a.root.pump()
    assert calls==[]
    def fail(text):
        raise ValueError("synthetic append failure")
    window.append_text=fail
    t,out=worker(lambda:sink.append_text("exception"))
    a.root.pump()
    finish(t)
    assert isinstance(out.get("error"),ValueError)
    window.append_text=calls.append
    t,out=worker(lambda:sink.append_text("accepted"))
    a.root.pump()
    finish(t)
    assert out=={"value":True}
    assert calls==["accepted"]
