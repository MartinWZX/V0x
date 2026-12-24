import importlib, inspect
mod = importlib.import_module('v0x.infra.code_stripper')
fn = getattr(mod, 'match_posix_glob')
assert callable(fn), f'Not callable: match_posix_glob'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.code_stripper', 'match_posix_glob', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
