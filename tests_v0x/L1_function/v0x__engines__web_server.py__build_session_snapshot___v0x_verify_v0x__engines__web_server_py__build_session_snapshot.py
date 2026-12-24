import importlib, inspect
mod = importlib.import_module('v0x.engines.web_server')
fn = getattr(mod, 'build_session_snapshot')
assert callable(fn), f'Not callable: build_session_snapshot'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.web_server', 'build_session_snapshot', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
