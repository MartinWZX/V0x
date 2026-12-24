import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
fn = getattr(mod, 'ensure_v0x_info_exclude')
assert callable(fn), f'Not callable: ensure_v0x_info_exclude'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.worktree_manager', 'ensure_v0x_info_exclude', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
