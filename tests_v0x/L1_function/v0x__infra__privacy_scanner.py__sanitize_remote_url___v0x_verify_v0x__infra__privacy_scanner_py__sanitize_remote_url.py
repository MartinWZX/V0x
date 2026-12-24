import importlib, inspect
mod = importlib.import_module('v0x.infra.privacy_scanner')
fn = getattr(mod, 'sanitize_remote_url')
assert callable(fn), f'Not callable: sanitize_remote_url'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.privacy_scanner', 'sanitize_remote_url', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
