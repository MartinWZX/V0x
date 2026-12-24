import importlib, inspect
mod = importlib.import_module('v0x.core.autopilot')
fn = getattr(mod, 'validate_max_steps')
assert callable(fn), f'Not callable: validate_max_steps'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.autopilot', 'validate_max_steps', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
