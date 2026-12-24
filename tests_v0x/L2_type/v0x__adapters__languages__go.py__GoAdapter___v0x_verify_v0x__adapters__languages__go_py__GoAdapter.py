import importlib, inspect
mod = importlib.import_module('v0x.adapters.languages.go')
cls = getattr(mod, 'GoAdapter')
assert inspect.isclass(cls), f'Not a class: GoAdapter'
mro_names = [c.__name__ for c in cls.__mro__[:4]]
print('T2_TYPE_OK', 'v0x.adapters.languages.go', 'GoAdapter', len(dir(cls)))
print('T2_MRO_OK', ','.join(mro_names))
