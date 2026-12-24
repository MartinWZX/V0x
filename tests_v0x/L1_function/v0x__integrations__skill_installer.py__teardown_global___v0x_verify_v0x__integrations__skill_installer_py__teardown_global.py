import importlib, inspect
mod = importlib.import_module('v0x.integrations.skill_installer')
fn = getattr(mod, 'teardown_global')
assert callable(fn), f'Not callable: teardown_global'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.integrations.skill_installer', 'teardown_global', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
