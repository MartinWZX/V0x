import importlib, inspect
mod = importlib.import_module('v0x.engines.diff_engine')
fn = getattr(mod, 'find_reachable_private_helpers')
assert callable(fn), f'Not callable: find_reachable_private_helpers'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.diff_engine', 'find_reachable_private_helpers', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
