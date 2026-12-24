import importlib, inspect
mod = importlib.import_module('v0x.core.autopilot')
fn = getattr(mod, 'run_autopilot')
assert callable(fn), f'Not callable: run_autopilot'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.autopilot', 'run_autopilot', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
