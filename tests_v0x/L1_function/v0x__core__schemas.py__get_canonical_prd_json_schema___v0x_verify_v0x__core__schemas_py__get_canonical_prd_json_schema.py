import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
fn = getattr(mod, 'get_canonical_prd_json_schema')
assert callable(fn), f'Not callable: get_canonical_prd_json_schema'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.schemas', 'get_canonical_prd_json_schema', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
