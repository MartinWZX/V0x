import importlib, inspect
mod = importlib.import_module('v0x.cli')
fn = getattr(mod, 'normalize_cli_argv')
assert callable(fn), f'Not callable: normalize_cli_argv'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.cli', 'normalize_cli_argv', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
