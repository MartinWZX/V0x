import importlib, inspect
mod = importlib.import_module('v0x.adapters.treesitter_adapter')
cls = getattr(mod, 'TreeSitterAdapter')
attr = getattr(cls, 'extract_local_variables_in_span')
raw_target = inspect.getattr_static(cls, 'extract_local_variables_in_span')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.adapters.treesitter_adapter', 'TreeSitterAdapter', 'extract_local_variables_in_span', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'extract_local_variables_in_span'))
