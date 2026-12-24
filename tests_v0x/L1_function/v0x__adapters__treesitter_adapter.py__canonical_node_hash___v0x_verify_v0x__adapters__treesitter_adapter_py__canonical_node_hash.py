import importlib, inspect
mod = importlib.import_module('v0x.adapters.treesitter_adapter')
fn = getattr(mod, 'canonical_node_hash')
assert callable(fn), f'Not callable: canonical_node_hash'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.adapters.treesitter_adapter', 'canonical_node_hash', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
