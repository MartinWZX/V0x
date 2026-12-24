import importlib, inspect
mod = importlib.import_module('v0x.drivers.auto_driver')
fn = getattr(mod, 'resolve_driver')
assert callable(fn), f'Not callable: resolve_driver'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.drivers.auto_driver', 'resolve_driver', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
