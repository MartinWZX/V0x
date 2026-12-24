import importlib, inspect
mod = importlib.import_module('v0x.integrations.skill_installer')
cls = getattr(mod, 'SkillInstallError')
attr = getattr(cls, '__init__')
raw_target = inspect.getattr_static(cls, '__init__')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.integrations.skill_installer', 'SkillInstallError', '__init__', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, '__init__'))
