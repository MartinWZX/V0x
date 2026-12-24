import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
fn = getattr(mod, 'current_branch')
assert callable(fn), f'Not callable: current_branch'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.worktree_manager', 'current_branch', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
