import importlib, inspect
mod = importlib.import_module('v0x.core.state_machine')
fn = getattr(mod, '_new_id')
assert callable(fn), f'Not callable: _new_id'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.state_machine', '_new_id', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
