import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
cls = getattr(mod, 'TierTestReport')
attr = getattr(cls, 'enforce_overall_passed_and_distinct_citations')
raw_target = inspect.getattr_static(cls, 'enforce_overall_passed_and_distinct_citations')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.core.schemas', 'TierTestReport', 'enforce_overall_passed_and_distinct_citations', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'enforce_overall_passed_and_distinct_citations'))
