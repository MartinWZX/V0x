import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
fn = getattr(mod, 'release_merge_to_target')
assert callable(fn), f'Not callable: release_merge_to_target'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.worktree_manager', 'release_merge_to_target', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
