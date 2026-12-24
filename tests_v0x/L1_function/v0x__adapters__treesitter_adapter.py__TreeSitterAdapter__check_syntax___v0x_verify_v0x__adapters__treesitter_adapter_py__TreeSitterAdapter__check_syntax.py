import importlib, inspect
mod = importlib.import_module('v0x.adapters.treesitter_adapter')
cls = getattr(mod, 'TreeSitterAdapter')
attr = getattr(cls, 'check_syntax')
raw_target = inspect.getattr_static(cls, 'check_syntax')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.adapters.treesitter_adapter', 'TreeSitterAdapter', 'check_syntax', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'check_syntax'))
