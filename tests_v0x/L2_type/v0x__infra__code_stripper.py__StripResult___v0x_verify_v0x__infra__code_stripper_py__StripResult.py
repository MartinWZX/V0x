import importlib, inspect
mod = importlib.import_module('v0x.infra.code_stripper')
cls = getattr(mod, 'StripResult')
assert inspect.isclass(cls), f'Not a class: StripResult'
mro_names = [c.__name__ for c in cls.__mro__[:4]]
print('T2_TYPE_OK', 'v0x.infra.code_stripper', 'StripResult', len(dir(cls)))
print('T2_MRO_OK', ','.join(mro_names))
