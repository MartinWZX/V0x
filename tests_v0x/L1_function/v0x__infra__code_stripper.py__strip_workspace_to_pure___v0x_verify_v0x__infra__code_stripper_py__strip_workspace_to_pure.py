import importlib, inspect
mod = importlib.import_module('v0x.infra.code_stripper')
fn = getattr(mod, 'strip_workspace_to_pure')
assert callable(fn), f'Not callable: strip_workspace_to_pure'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.code_stripper', 'strip_workspace_to_pure', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
