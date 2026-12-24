import importlib, inspect
mod = importlib.import_module('v0x.cli')
fn = getattr(mod, 'load_json_option')
assert callable(fn), f'Not callable: load_json_option'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.cli', 'load_json_option', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
