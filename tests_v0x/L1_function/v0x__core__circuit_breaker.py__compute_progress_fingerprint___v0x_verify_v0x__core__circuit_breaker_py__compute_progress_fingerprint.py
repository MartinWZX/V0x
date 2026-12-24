import importlib, inspect
mod = importlib.import_module('v0x.core.circuit_breaker')
fn = getattr(mod, 'compute_progress_fingerprint')
assert callable(fn), f'Not callable: compute_progress_fingerprint'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.circuit_breaker', 'compute_progress_fingerprint', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
