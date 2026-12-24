import importlib, inspect
mod = importlib.import_module('v0x.infra.cache_ledger')
cls = getattr(mod, 'CacheLedger')
attr = getattr(cls, 'cancel_all_pending_for_session')
raw_target = inspect.getattr_static(cls, 'cancel_all_pending_for_session')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.infra.cache_ledger', 'CacheLedger', 'cancel_all_pending_for_session', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'cancel_all_pending_for_session'))
