import importlib, inspect
mod = importlib.import_module('v0x.infra.code_stripper')
fn = getattr(mod, 'detect_stub_entities')
assert callable(fn), f'Not callable: detect_stub_entities'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.code_stripper', 'detect_stub_entities', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
