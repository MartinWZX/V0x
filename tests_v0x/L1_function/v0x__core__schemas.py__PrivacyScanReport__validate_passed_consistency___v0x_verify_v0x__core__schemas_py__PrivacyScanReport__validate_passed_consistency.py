import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
cls = getattr(mod, 'PrivacyScanReport')
attr = getattr(cls, 'validate_passed_consistency')
raw_target = inspect.getattr_static(cls, 'validate_passed_consistency')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.core.schemas', 'PrivacyScanReport', 'validate_passed_consistency', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'validate_passed_consistency'))
