import importlib, inspect
mod = importlib.import_module('v0x.engines.test_runner')
fn = getattr(mod, 'cleanup_session_sandbox')
assert callable(fn), f'Not callable: cleanup_session_sandbox'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.test_runner', 'cleanup_session_sandbox', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
