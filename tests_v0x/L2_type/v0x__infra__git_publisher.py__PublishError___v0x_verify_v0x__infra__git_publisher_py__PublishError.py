import importlib, inspect
mod = importlib.import_module('v0x.infra.git_publisher')
cls = getattr(mod, 'PublishError')
assert inspect.isclass(cls), f'Not a class: PublishError'
mro_names = [c.__name__ for c in cls.__mro__[:4]]
print('T2_TYPE_OK', 'v0x.infra.git_publisher', 'PublishError', len(dir(cls)))
print('T2_MRO_OK', ','.join(mro_names))
