import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
fn = getattr(mod, 'is_working_tree_clean')
assert callable(fn), f'Not callable: is_working_tree_clean'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.worktree_manager', 'is_working_tree_clean', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
