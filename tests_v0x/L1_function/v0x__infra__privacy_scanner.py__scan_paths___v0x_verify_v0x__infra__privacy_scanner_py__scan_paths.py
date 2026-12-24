import importlib, inspect
mod = importlib.import_module('v0x.infra.privacy_scanner')
fn = getattr(mod, 'scan_paths')
assert callable(fn), f'Not callable: scan_paths'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.privacy_scanner', 'scan_paths', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
