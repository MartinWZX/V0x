import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
fn = getattr(mod, 'ensure_repo_ready_for_session')
assert callable(fn), f'Not callable: ensure_repo_ready_for_session'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.worktree_manager', 'ensure_repo_ready_for_session', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
