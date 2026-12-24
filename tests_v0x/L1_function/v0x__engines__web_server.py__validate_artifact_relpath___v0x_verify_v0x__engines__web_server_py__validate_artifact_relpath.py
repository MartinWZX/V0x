import importlib, inspect
mod = importlib.import_module('v0x.engines.web_server')
fn = getattr(mod, 'validate_artifact_relpath')
assert callable(fn), f'Not callable: validate_artifact_relpath'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.web_server', 'validate_artifact_relpath', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
