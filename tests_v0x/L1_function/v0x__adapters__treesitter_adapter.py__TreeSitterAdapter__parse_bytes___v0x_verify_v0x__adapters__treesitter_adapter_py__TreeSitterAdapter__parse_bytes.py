import importlib, inspect
mod = importlib.import_module('v0x.adapters.treesitter_adapter')
cls = getattr(mod, 'TreeSitterAdapter')
attr = getattr(cls, 'parse_bytes')
raw_target = inspect.getattr_static(cls, 'parse_bytes')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.adapters.treesitter_adapter', 'TreeSitterAdapter', 'parse_bytes', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'parse_bytes'))
