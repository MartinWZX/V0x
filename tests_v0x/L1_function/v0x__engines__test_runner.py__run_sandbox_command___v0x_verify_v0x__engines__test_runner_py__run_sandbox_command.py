import importlib, inspect
mod = importlib.import_module('v0x.engines.test_runner')
fn = getattr(mod, 'run_sandbox_command')
assert callable(fn), f'Not callable: run_sandbox_command'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.test_runner', 'run_sandbox_command', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
