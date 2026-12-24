import importlib, inspect
mod = importlib.import_module('v0x.infra.privacy_scanner')
fn = getattr(mod, 'scan_repository_privacy')
assert callable(fn), f'Not callable: scan_repository_privacy'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.privacy_scanner', 'scan_repository_privacy', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
