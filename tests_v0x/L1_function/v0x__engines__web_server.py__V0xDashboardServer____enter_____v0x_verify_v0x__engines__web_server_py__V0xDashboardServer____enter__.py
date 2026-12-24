import importlib, inspect
mod = importlib.import_module('v0x.engines.web_server')
cls = getattr(mod, 'V0xDashboardServer')
attr = getattr(cls, '__enter__')
raw_target = inspect.getattr_static(cls, '__enter__')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.engines.web_server', 'V0xDashboardServer', '__enter__', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, '__enter__'))
