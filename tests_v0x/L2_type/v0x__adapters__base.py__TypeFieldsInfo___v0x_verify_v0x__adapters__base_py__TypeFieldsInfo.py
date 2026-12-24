import importlib, inspect
mod = importlib.import_module('v0x.adapters.base')
cls = getattr(mod, 'TypeFieldsInfo')
assert inspect.isclass(cls), f'Not a class: TypeFieldsInfo'
mro_names = [c.__name__ for c in cls.__mro__[:4]]
print('T2_TYPE_OK', 'v0x.adapters.base', 'TypeFieldsInfo', len(dir(cls)))
print('T2_MRO_OK', ','.join(mro_names))
