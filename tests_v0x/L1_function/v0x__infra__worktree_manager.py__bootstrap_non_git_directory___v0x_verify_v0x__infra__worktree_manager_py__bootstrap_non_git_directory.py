import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
fn = getattr(mod, 'bootstrap_non_git_directory')
assert callable(fn), f'Not callable: bootstrap_non_git_directory'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.worktree_manager', 'bootstrap_non_git_directory', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
