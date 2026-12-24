import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
cls = getattr(mod, 'BuildManifest')
attr = getattr(cls, 'validate_created_files')
raw_target = inspect.getattr_static(cls, 'validate_created_files')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.core.schemas', 'BuildManifest', 'validate_created_files', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'validate_created_files'))
