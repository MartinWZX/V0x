import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
fn = getattr(mod, 'verify_exact_case_relpath')
assert callable(fn), f'Not callable: verify_exact_case_relpath'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.worktree_manager', 'verify_exact_case_relpath', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
