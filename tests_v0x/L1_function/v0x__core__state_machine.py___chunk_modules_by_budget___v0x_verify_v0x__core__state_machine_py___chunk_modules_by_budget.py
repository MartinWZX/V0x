import importlib, inspect
mod = importlib.import_module('v0x.core.state_machine')
fn = getattr(mod, '_chunk_modules_by_budget')
assert callable(fn), f'Not callable: _chunk_modules_by_budget'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.state_machine', '_chunk_modules_by_budget', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
