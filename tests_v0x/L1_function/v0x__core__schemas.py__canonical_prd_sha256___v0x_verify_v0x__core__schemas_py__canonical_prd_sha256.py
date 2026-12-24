import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
fn = getattr(mod, 'canonical_prd_sha256')
assert callable(fn), f'Not callable: canonical_prd_sha256'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.schemas', 'canonical_prd_sha256', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
