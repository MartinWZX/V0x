import importlib, inspect
mod = importlib.import_module('v0x.engines.web_server')
cls = getattr(mod, 'V0xDashboardServer')
assert inspect.isclass(cls), f'Not a class: V0xDashboardServer'
mro_names = [c.__name__ for c in cls.__mro__[:4]]
print('T2_TYPE_OK', 'v0x.engines.web_server', 'V0xDashboardServer', len(dir(cls)))
print('T2_MRO_OK', ','.join(mro_names))
