import ast
from pathlib import Path
from types import SimpleNamespace
import pytest

def methods():
    tree=ast.parse(Path("main.py").read_text(encoding="utf-8"))
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=="ScreenshotApp")
    names={"request_exit","reset_app","_request_notes_exit","_close_notes"}
    ns={}
    exec(compile(ast.Module(body=[n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name in names],type_ignores=[]),"main.py","exec"),ns)
    return ns

@pytest.mark.parametrize("restart",[False,True])
def test_exit_gate(restart):
    ns=methods()
    calls=[]
    allowed=[False]
    notes=SimpleNamespace(close=lambda: calls.append("close") or allowed[0],
                          report_failure=lambda: calls.append("report"))
    app=SimpleNamespace(_sticky_notes=notes, restart_requested=False,
        icon=SimpleNamespace(stop=lambda:calls.append("stop")),
        root=SimpleNamespace(quit=lambda:calls.append("quit"),after=lambda ms,cb:cb()),
        _run_on_ui_thread=lambda cb:cb())
    for name in ("_request_notes_exit","_close_notes"):
        if name in ns:
            setattr(app,name,lambda *a,n=name:ns[n](app,*a))
    action=ns["reset_app" if restart else "request_exit"]
    action(app,None,None)
    assert calls==["close","report"] and not app.restart_requested
    allowed[0]=True
    action(app,None,None)
    assert calls[-2:]==["close","quit"] and app.restart_requested==restart
    action(app,None,None)
    assert calls.count("quit")==1
