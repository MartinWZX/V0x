import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
fn = getattr(mod, 'compute_git_diff_between_commits')
assert callable(fn), f'Not callable: compute_git_diff_between_commits'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.worktree_manager', 'compute_git_diff_between_commits', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
