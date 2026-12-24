import importlib, inspect
mod = importlib.import_module('v0x.engines.diff_engine')
fn = getattr(mod, 'compute_full_repo_freeze_closure')
assert callable(fn), f'Not callable: compute_full_repo_freeze_closure'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.diff_engine', 'compute_full_repo_freeze_closure', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
