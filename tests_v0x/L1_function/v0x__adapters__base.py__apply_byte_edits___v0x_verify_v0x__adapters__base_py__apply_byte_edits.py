import importlib, inspect
mod = importlib.import_module('v0x.adapters.base')
fn = getattr(mod, 'apply_byte_edits')
assert callable(fn), f'Not callable: apply_byte_edits'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.adapters.base', 'apply_byte_edits', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
