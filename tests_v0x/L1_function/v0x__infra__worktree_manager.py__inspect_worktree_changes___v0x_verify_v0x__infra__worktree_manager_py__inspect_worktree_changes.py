import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
fn = getattr(mod, 'inspect_worktree_changes')
assert callable(fn), f'Not callable: inspect_worktree_changes'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.worktree_manager', 'inspect_worktree_changes', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
