import importlib, inspect
mod = importlib.import_module('v0x.adapters.languages.python')
cls = getattr(mod, 'PythonAdapter')
attr = getattr(cls, 'extract_module_preamble_ast')
raw_target = inspect.getattr_static(cls, 'extract_module_preamble_ast')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.adapters.languages.python', 'PythonAdapter', 'extract_module_preamble_ast', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'extract_module_preamble_ast'))
