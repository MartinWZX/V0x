import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
cls = getattr(mod, 'DocsSynthesisOutput')
attr = getattr(cls, 'validate_workspace')
raw_target = inspect.getattr_static(cls, 'validate_workspace')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.core.schemas', 'DocsSynthesisOutput', 'validate_workspace', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'validate_workspace'))
