import importlib, inspect
mod = importlib.import_module('v0x.adapters.treesitter_adapter')
fn = getattr(mod, 'extract_call_target_name')
assert callable(fn), f'Not callable: extract_call_target_name'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.adapters.treesitter_adapter', 'extract_call_target_name', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
