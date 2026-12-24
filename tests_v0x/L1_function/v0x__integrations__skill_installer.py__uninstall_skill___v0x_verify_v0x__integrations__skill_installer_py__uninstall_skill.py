import importlib, inspect
mod = importlib.import_module('v0x.integrations.skill_installer')
fn = getattr(mod, 'uninstall_skill')
assert callable(fn), f'Not callable: uninstall_skill'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.integrations.skill_installer', 'uninstall_skill', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
