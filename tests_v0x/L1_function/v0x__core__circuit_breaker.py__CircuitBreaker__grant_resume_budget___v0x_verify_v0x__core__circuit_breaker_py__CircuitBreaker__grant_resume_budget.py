import importlib, inspect
mod = importlib.import_module('v0x.core.circuit_breaker')
cls = getattr(mod, 'CircuitBreaker')
attr = getattr(cls, 'grant_resume_budget')
raw_target = inspect.getattr_static(cls, 'grant_resume_budget')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.core.circuit_breaker', 'CircuitBreaker', 'grant_resume_budget', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'grant_resume_budget'))
