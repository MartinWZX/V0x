import importlib, inspect
mod = importlib.import_module('v0x.adapters.treesitter_adapter')
fn = getattr(mod, 'sha256_text')
assert callable(fn), f'Not callable: sha256_text'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.adapters.treesitter_adapter', 'sha256_text', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
