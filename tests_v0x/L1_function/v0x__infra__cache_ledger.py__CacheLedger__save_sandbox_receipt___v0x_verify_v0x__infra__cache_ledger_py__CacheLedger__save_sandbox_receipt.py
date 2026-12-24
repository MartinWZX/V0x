import importlib, inspect
mod = importlib.import_module('v0x.infra.cache_ledger')
cls = getattr(mod, 'CacheLedger')
attr = getattr(cls, 'save_sandbox_receipt')
raw_target = inspect.getattr_static(cls, 'save_sandbox_receipt')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.infra.cache_ledger', 'CacheLedger', 'save_sandbox_receipt', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'save_sandbox_receipt'))
