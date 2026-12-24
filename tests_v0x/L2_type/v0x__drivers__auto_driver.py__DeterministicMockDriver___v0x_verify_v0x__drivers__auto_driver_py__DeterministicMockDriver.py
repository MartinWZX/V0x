import importlib, inspect
mod = importlib.import_module('v0x.drivers.auto_driver')
cls = getattr(mod, 'DeterministicMockDriver')
assert inspect.isclass(cls), f'Not a class: DeterministicMockDriver'
mro_names = [c.__name__ for c in cls.__mro__[:4]]
print('T2_TYPE_OK', 'v0x.drivers.auto_driver', 'DeterministicMockDriver', len(dir(cls)))
print('T2_MRO_OK', ','.join(mro_names))
