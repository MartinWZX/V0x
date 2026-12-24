import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
cls = getattr(mod, 'ReviewPatchOutput')
attr = getattr(cls, 'validate_unique_question_ids')
raw_target = inspect.getattr_static(cls, 'validate_unique_question_ids')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.core.schemas', 'ReviewPatchOutput', 'validate_unique_question_ids', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'validate_unique_question_ids'))
