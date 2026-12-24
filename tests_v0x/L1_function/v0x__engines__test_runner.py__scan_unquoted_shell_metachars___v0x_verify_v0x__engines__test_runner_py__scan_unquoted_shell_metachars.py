import importlib, inspect
mod = importlib.import_module('v0x.engines.test_runner')
fn = getattr(mod, 'scan_unquoted_shell_metachars')
assert callable(fn), f'Not callable: scan_unquoted_shell_metachars'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.test_runner', 'scan_unquoted_shell_metachars', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
