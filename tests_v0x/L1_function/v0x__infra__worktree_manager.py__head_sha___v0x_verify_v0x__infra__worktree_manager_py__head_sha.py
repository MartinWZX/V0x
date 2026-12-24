import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
fn = getattr(mod, 'head_sha')
assert callable(fn), f'Not callable: head_sha'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.worktree_manager', 'head_sha', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
