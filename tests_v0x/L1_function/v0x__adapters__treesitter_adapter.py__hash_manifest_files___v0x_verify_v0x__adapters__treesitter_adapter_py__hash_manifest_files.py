import importlib, inspect
mod = importlib.import_module('v0x.adapters.treesitter_adapter')
fn = getattr(mod, 'hash_manifest_files')
assert callable(fn), f'Not callable: hash_manifest_files'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.adapters.treesitter_adapter', 'hash_manifest_files', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
