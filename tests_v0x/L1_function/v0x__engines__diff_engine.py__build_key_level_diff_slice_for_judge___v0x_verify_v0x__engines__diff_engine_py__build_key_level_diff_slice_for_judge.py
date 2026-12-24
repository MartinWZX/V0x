import importlib, inspect
mod = importlib.import_module('v0x.engines.diff_engine')
fn = getattr(mod, 'build_key_level_diff_slice_for_judge')
assert callable(fn), f'Not callable: build_key_level_diff_slice_for_judge'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.diff_engine', 'build_key_level_diff_slice_for_judge', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
