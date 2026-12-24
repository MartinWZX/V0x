import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
cls = getattr(mod, 'PRDSpec')
attr = getattr(cls, 'validate_internal_referential_integrity')
raw_target = inspect.getattr_static(cls, 'validate_internal_referential_integrity')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.core.schemas', 'PRDSpec', 'validate_internal_referential_integrity', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'validate_internal_referential_integrity'))
