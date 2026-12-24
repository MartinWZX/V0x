import importlib, inspect
mod = importlib.import_module('v0x.engines.test_runner')
fn = getattr(mod, 'strip_runner_prefix')
assert callable(fn), f'Not callable: strip_runner_prefix'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.test_runner', 'strip_runner_prefix', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
