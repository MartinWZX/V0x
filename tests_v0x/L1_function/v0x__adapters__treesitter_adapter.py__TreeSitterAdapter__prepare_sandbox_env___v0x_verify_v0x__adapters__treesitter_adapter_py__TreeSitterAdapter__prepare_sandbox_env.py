import importlib, inspect
mod = importlib.import_module('v0x.adapters.treesitter_adapter')
cls = getattr(mod, 'TreeSitterAdapter')
attr = getattr(cls, 'prepare_sandbox_env')
raw_target = inspect.getattr_static(cls, 'prepare_sandbox_env')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.adapters.treesitter_adapter', 'TreeSitterAdapter', 'prepare_sandbox_env', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'prepare_sandbox_env'))
