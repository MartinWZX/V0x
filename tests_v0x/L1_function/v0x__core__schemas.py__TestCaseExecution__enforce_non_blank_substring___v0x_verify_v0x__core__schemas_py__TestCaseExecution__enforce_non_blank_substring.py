import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
cls = getattr(mod, 'TestCaseExecution')
attr = getattr(cls, 'enforce_non_blank_substring')
raw_target = inspect.getattr_static(cls, 'enforce_non_blank_substring')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.core.schemas', 'TestCaseExecution', 'enforce_non_blank_substring', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'enforce_non_blank_substring'))
