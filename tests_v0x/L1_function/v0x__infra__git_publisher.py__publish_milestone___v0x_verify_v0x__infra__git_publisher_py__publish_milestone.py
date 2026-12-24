import importlib, inspect
mod = importlib.import_module('v0x.infra.git_publisher')
fn = getattr(mod, 'publish_milestone')
assert callable(fn), f'Not callable: publish_milestone'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.git_publisher', 'publish_milestone', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
