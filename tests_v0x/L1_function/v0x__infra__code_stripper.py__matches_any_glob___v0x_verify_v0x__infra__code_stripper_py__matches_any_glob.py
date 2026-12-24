import importlib, inspect
mod = importlib.import_module('v0x.infra.code_stripper')
fn = getattr(mod, 'matches_any_glob')
assert callable(fn), f'Not callable: matches_any_glob'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.code_stripper', 'matches_any_glob', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
