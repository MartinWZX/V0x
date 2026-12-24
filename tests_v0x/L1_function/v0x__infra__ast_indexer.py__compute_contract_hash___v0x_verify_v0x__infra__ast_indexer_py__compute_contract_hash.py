import importlib, inspect
mod = importlib.import_module('v0x.infra.ast_indexer')
fn = getattr(mod, 'compute_contract_hash')
assert callable(fn), f'Not callable: compute_contract_hash'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.ast_indexer', 'compute_contract_hash', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
