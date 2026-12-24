import importlib, inspect
mod = importlib.import_module('v0x.engines.diff_engine')
fn = getattr(mod, 'compute_schema_field_diffs')
assert callable(fn), f'Not callable: compute_schema_field_diffs'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.diff_engine', 'compute_schema_field_diffs', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
