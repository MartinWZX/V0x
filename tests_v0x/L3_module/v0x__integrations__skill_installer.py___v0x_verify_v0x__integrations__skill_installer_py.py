import importlib, inspect
mod = importlib.import_module('v0x.integrations.skill_installer')
pub_fns = [k for k, v in inspect.getmembers(mod, inspect.isfunction) if not k.startswith('_') and getattr(v, '__module__', '') == mod.__name__]
pub_cls = [k for k, v in inspect.getmembers(mod, inspect.isclass) if not k.startswith('_') and getattr(v, '__module__', '') == mod.__name__]
assert mod.__name__ == 'v0x.integrations.skill_installer'
print('T4_MODULE_OK', 'v0x/integrations/skill_installer.py', len(pub_cls), len(pub_fns))
print('T4_EXPORTS_OK', ','.join(sorted(pub_cls)[:5]), ','.join(sorted(pub_fns)[:5]))
