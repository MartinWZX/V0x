import importlib, inspect
mod = importlib.import_module('v0x.engines.test_runner')
fn = getattr(mod, 'verify_tier_test_report')
assert callable(fn), f'Not callable: verify_tier_test_report'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.test_runner', 'verify_tier_test_report', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
