import importlib, inspect
mod = importlib.import_module('v0x.infra.hooks')
fn = getattr(mod, 'pre_push_privacy_and_security_guard_hook')
assert callable(fn), f'Not callable: pre_push_privacy_and_security_guard_hook'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.hooks', 'pre_push_privacy_and_security_guard_hook', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
