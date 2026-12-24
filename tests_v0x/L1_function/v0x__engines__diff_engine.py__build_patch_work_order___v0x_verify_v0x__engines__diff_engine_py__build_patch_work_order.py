import importlib, inspect
mod = importlib.import_module('v0x.engines.diff_engine')
fn = getattr(mod, 'build_patch_work_order')
assert callable(fn), f'Not callable: build_patch_work_order'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.diff_engine', 'build_patch_work_order', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
