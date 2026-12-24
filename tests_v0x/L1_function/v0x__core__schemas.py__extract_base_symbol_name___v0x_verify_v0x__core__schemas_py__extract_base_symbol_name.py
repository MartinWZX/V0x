import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
fn = getattr(mod, 'extract_base_symbol_name')
assert callable(fn), f'Not callable: extract_base_symbol_name'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.schemas', 'extract_base_symbol_name', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
