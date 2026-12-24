import importlib, inspect
mod = importlib.import_module('v0x.cli')
fn = getattr(mod, 'main')
assert callable(fn), f'Not callable: main'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.cli', 'main', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
