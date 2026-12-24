import importlib, inspect
mod = importlib.import_module('v0x.adapters.registry')
cls = getattr(mod, 'AdapterRegistry')
attr = getattr(cls, 'default_test_command_for_language')
raw_target = inspect.getattr_static(cls, 'default_test_command_for_language')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.adapters.registry', 'AdapterRegistry', 'default_test_command_for_language', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'default_test_command_for_language'))
