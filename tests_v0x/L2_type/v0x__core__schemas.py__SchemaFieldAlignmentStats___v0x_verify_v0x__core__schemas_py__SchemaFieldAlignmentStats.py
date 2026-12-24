import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
cls = getattr(mod, 'SchemaFieldAlignmentStats')
assert inspect.isclass(cls), f'Not a class: SchemaFieldAlignmentStats'
mro_names = [c.__name__ for c in cls.__mro__[:4]]
print('T2_TYPE_OK', 'v0x.core.schemas', 'SchemaFieldAlignmentStats', len(dir(cls)))
print('T2_MRO_OK', ','.join(mro_names))
