import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
cls = getattr(mod, 'PatchWorkOrder')
attr = getattr(cls, 'validate_worktree_and_permissions')
raw_target = inspect.getattr_static(cls, 'validate_worktree_and_permissions')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.core.schemas', 'PatchWorkOrder', 'validate_worktree_and_permissions', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'validate_worktree_and_permissions'))
