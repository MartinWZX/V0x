import importlib, inspect
mod = importlib.import_module('v0x.adapters.languages.rust')
cls = getattr(mod, 'RustAdapter')
attr = getattr(cls, 'extract_entities_and_calls')
raw_target = inspect.getattr_static(cls, 'extract_entities_and_calls')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.adapters.languages.rust', 'RustAdapter', 'extract_entities_and_calls', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'extract_entities_and_calls'))
