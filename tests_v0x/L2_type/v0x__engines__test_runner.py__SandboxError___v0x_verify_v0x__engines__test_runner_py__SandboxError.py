import importlib, inspect
mod = importlib.import_module('v0x.engines.test_runner')
cls = getattr(mod, 'SandboxError')
assert inspect.isclass(cls), f'Not a class: SandboxError'
mro_names = [c.__name__ for c in cls.__mro__[:4]]
print('T2_TYPE_OK', 'v0x.engines.test_runner', 'SandboxError', len(dir(cls)))
print('T2_MRO_OK', ','.join(mro_names))
