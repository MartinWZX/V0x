import importlib, inspect
mod = importlib.import_module('v0x.adapters.languages.python')
cls = getattr(mod, 'PythonAdapter')
attr = getattr(cls, 'detect_ast_skip_markers')
raw_target = inspect.getattr_static(cls, 'detect_ast_skip_markers')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.adapters.languages.python', 'PythonAdapter', 'detect_ast_skip_markers', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'detect_ast_skip_markers'))
