import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
fn = getattr(mod, 'commit_worktree_changes')
assert callable(fn), f'Not callable: commit_worktree_changes'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.worktree_manager', 'commit_worktree_changes', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
