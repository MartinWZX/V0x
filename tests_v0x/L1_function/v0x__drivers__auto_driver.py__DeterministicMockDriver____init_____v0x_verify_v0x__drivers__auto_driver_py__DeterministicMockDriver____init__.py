import importlib, inspect
mod = importlib.import_module('v0x.drivers.auto_driver')
cls = getattr(mod, 'DeterministicMockDriver')
attr = getattr(cls, '__init__')
raw_target = inspect.getattr_static(cls, '__init__')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.drivers.auto_driver', 'DeterministicMockDriver', '__init__', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, '__init__'))
