import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
fn = getattr(mod, 'create_worktree')
assert callable(fn), f'Not callable: create_worktree'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.worktree_manager', 'create_worktree', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
