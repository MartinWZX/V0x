import importlib, inspect
mod = importlib.import_module('v0x.adapters.treesitter_adapter')
cls = getattr(mod, 'TreeSitterAdapter')
assert inspect.isclass(cls), f'Not a class: TreeSitterAdapter'
mro_names = [c.__name__ for c in cls.__mro__[:4]]
print('T2_TYPE_OK', 'v0x.adapters.treesitter_adapter', 'TreeSitterAdapter', len(dir(cls)))
print('T2_MRO_OK', ','.join(mro_names))
