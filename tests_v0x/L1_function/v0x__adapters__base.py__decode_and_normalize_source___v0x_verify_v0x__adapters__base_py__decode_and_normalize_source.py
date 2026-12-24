import importlib, inspect
mod = importlib.import_module('v0x.adapters.base')
fn = getattr(mod, 'decode_and_normalize_source')
assert callable(fn), f'Not callable: decode_and_normalize_source'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.adapters.base', 'decode_and_normalize_source', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
