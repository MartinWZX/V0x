import importlib, inspect
mod = importlib.import_module('v0x.core.state_machine')
fn = getattr(mod, 'detect_project_mode')
assert callable(fn), f'Not callable: detect_project_mode'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.state_machine', 'detect_project_mode', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
