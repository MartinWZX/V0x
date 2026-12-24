import importlib, inspect
mod = importlib.import_module('v0x.core.protocol_broker')
fn = getattr(mod, 'apply_prd_patch')
assert callable(fn), f'Not callable: apply_prd_patch'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.protocol_broker', 'apply_prd_patch', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
