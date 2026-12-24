import importlib, inspect
mod = importlib.import_module('v0x.cli')
fn = getattr(mod, 'sandbox_cmd')
assert callable(fn), f'Not callable: sandbox_cmd'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.cli', 'sandbox_cmd', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
