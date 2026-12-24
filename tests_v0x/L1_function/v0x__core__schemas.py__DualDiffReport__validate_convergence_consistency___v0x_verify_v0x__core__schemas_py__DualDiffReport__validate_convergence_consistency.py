import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
cls = getattr(mod, 'DualDiffReport')
attr = getattr(cls, 'validate_convergence_consistency')
raw_target = inspect.getattr_static(cls, 'validate_convergence_consistency')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.core.schemas', 'DualDiffReport', 'validate_convergence_consistency', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'validate_convergence_consistency'))
