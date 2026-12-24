import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
cls = getattr(mod, 'WorktreeChangeReport')
attr = getattr(cls, 'is_valid')
raw_target = inspect.getattr_static(cls, 'is_valid')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.infra.worktree_manager', 'WorktreeChangeReport', 'is_valid', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'is_valid'))
