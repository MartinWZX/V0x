import importlib, inspect
mod = importlib.import_module('v0x.adapters.registry')
cls = getattr(mod, 'AdapterRegistry')
attr = getattr(cls, 'resolve_for_file')
raw_target = inspect.getattr_static(cls, 'resolve_for_file')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.adapters.registry', 'AdapterRegistry', 'resolve_for_file', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'resolve_for_file'))
