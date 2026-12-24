import importlib, inspect
mod = importlib.import_module('v0x.engines.diff_engine')
fn = getattr(mod, 'flatten_prd_to_schema_keys')
assert callable(fn), f'Not callable: flatten_prd_to_schema_keys'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.diff_engine', 'flatten_prd_to_schema_keys', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
