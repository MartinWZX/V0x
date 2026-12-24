import importlib, inspect
mod = importlib.import_module('v0x.drivers.auto_driver')
cls = getattr(mod, 'OpenAICompatHTTPDriver')
assert inspect.isclass(cls), f'Not a class: OpenAICompatHTTPDriver'
mro_names = [c.__name__ for c in cls.__mro__[:4]]
print('T2_TYPE_OK', 'v0x.drivers.auto_driver', 'OpenAICompatHTTPDriver', len(dir(cls)))
print('T2_MRO_OK', ','.join(mro_names))
