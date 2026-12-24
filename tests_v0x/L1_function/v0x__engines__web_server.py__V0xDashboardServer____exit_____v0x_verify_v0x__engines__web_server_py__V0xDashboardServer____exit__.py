import importlib, inspect
mod = importlib.import_module('v0x.engines.web_server')
cls = getattr(mod, 'V0xDashboardServer')
attr = getattr(cls, '__exit__')
raw_target = inspect.getattr_static(cls, '__exit__')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.engines.web_server', 'V0xDashboardServer', '__exit__', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, '__exit__'))
