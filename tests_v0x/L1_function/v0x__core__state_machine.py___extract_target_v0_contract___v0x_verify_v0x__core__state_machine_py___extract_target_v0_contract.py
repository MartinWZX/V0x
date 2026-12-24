import importlib, inspect
mod = importlib.import_module('v0x.core.state_machine')
fn = getattr(mod, '_extract_target_v0_contract')
assert callable(fn), f'Not callable: _extract_target_v0_contract'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.state_machine', '_extract_target_v0_contract', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
