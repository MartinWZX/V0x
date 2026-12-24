import importlib, inspect
mod = importlib.import_module('v0x.infra.cache_ledger')
cls = getattr(mod, 'CacheLedger')
attr = getattr(cls, 'update_dispatch_status')
raw_target = inspect.getattr_static(cls, 'update_dispatch_status')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.infra.cache_ledger', 'CacheLedger', 'update_dispatch_status', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'update_dispatch_status'))
