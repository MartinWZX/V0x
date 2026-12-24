import importlib, inspect
mod = importlib.import_module('v0x.core.protocol_broker')
fn = getattr(mod, 'reduce_reverse_prd')
assert callable(fn), f'Not callable: reduce_reverse_prd'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.protocol_broker', 'reduce_reverse_prd', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
