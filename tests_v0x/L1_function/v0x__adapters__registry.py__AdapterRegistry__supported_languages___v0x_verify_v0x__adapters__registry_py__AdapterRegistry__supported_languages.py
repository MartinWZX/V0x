import importlib, inspect
mod = importlib.import_module('v0x.adapters.registry')
cls = getattr(mod, 'AdapterRegistry')
attr = getattr(cls, 'supported_languages')
raw_target = inspect.getattr_static(cls, 'supported_languages')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.adapters.registry', 'AdapterRegistry', 'supported_languages', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'supported_languages'))
