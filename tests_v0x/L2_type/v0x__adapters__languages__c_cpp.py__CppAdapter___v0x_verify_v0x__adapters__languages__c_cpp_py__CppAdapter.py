import importlib, inspect
mod = importlib.import_module('v0x.adapters.languages.c_cpp')
cls = getattr(mod, 'CppAdapter')
assert inspect.isclass(cls), f'Not a class: CppAdapter'
mro_names = [c.__name__ for c in cls.__mro__[:4]]
print('T2_TYPE_OK', 'v0x.adapters.languages.c_cpp', 'CppAdapter', len(dir(cls)))
print('T2_MRO_OK', ','.join(mro_names))
