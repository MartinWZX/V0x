import importlib, inspect
mod = importlib.import_module('v0x.integrations.skill_installer')
cls = getattr(mod, 'SkillInstallError')
assert inspect.isclass(cls), f'Not a class: SkillInstallError'
mro_names = [c.__name__ for c in cls.__mro__[:4]]
print('T2_TYPE_OK', 'v0x.integrations.skill_installer', 'SkillInstallError', len(dir(cls)))
print('T2_MRO_OK', ','.join(mro_names))
