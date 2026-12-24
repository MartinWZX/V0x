import importlib, inspect
mod = importlib.import_module('v0x.engines.diff_engine')
fn = getattr(mod, 'build_compressed_vn_summary')
assert callable(fn), f'Not callable: build_compressed_vn_summary'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.diff_engine', 'build_compressed_vn_summary', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
