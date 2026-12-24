import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
fn = getattr(mod, 'remove_worktree')
assert callable(fn), f'Not callable: remove_worktree'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.worktree_manager', 'remove_worktree', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
