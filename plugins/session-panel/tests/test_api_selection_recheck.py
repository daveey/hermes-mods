"""Import-time publication rechecks a concurrently changing external selection."""
import builtins
import importlib.util
import sys
import threading
import types

import pytest
import test_api_generation_reload as helpers
reloads=helpers.reloads


@pytest.mark.parametrize('conflicting_legacy',[False,True])
def test_import_publication_rechecks_selection_after_first_absence(reloads,monkeypatch,conflicting_legacy):
    api,loader=reloads
    original_import=builtins.__import__
    original_thread=threading.Thread
    first_read=threading.Event()
    replaced=threading.Event()
    observations=[]
    armed=[]
    starts=[]
    loader.external_projection=None
    loader.legacy_fenced=False
    class ObservedLoader(types.ModuleType):
        def __getattribute__(self,name):
            value=super().__getattribute__(name)
            if name=='external_projection' and armed:
                observations.append(value)
                if len(observations)==1:
                    first_read.set()
                    assert replaced.wait(5),'controlled selection replacement did not settle'
            return value
    monkeypatch.setattr(loader,'__class__',ObservedLoader)
    def replace():
        if first_read.wait(5):
            loader.external_projection=types.SimpleNamespace()
            if conflicting_legacy:
                monkeypatch.setitem(sys.modules,api._FEED_KEY,types.SimpleNamespace(PROCESS_FEED=object()))
            replaced.set()
    writer=original_thread(target=replace,name='controlled-selection-replacement')
    class Start:
        def start(self):
            starts.append(True)
        def is_alive(self):
            return False
    def thread(*args,**kwargs):
        return Start() if kwargs.get('name')=='session-panel-start' else original_thread(*args,**kwargs)
    def compat_import(module,globals=None,locals=None,fromlist=(),level=0):
        if module=='hermes_cli' and 'serve_producer_lifecycle' in fromlist:
            armed.append(True)
            raise ImportError('old core without lifecycle seam')
        return original_import(module,globals,locals,fromlist,level)
    name='hermes_dashboard_plugin_selection_recheck'
    spec=importlib.util.spec_from_file_location(name,api.__file__)
    assert spec is not None and spec.loader is not None
    mounted=importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules,name,mounted)
    monkeypatch.setattr(threading,'Thread',thread)
    writer.start()
    try:
        with monkeypatch.context() as imports:
            imports.setattr(builtins,'__import__',compat_import)
            if conflicting_legacy:
                with pytest.raises(RuntimeError,match='conflicts with legacy panel custody'):
                    spec.loader.exec_module(mounted)
            else:
                spec.loader.exec_module(mounted)
        assert replaced.is_set()
        assert len(observations)==2
        assert starts==[]
    finally:
        writer.join(6)
        assert not writer.is_alive()
