import importlib, inspect
mod = importlib.import_module('v0x.infra.code_stripper')
fn = getattr(mod, 'prune_unreachable_private_dead_code')
assert callable(fn), f'Not callable: prune_unreachable_private_dead_code'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.code_stripper', 'prune_unreachable_private_dead_code', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
