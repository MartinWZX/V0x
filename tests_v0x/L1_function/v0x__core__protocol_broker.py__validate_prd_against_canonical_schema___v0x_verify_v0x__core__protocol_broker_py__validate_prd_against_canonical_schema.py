import importlib, inspect
mod = importlib.import_module('v0x.core.protocol_broker')
fn = getattr(mod, 'validate_prd_against_canonical_schema')
assert callable(fn), f'Not callable: validate_prd_against_canonical_schema'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.protocol_broker', 'validate_prd_against_canonical_schema', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
