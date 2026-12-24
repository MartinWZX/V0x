import importlib, inspect
mod = importlib.import_module('v0x.infra.ast_indexer')
fn = getattr(mod, 'index_repository_ast')
assert callable(fn), f'Not callable: index_repository_ast'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.ast_indexer', 'index_repository_ast', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
