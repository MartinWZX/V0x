import importlib, inspect
mod = importlib.import_module('v0x.core.protocol_broker')
cls = getattr(mod, 'ProtocolBroker')
attr = getattr(cls, 'assert_single_writer_available')
raw_target = inspect.getattr_static(cls, 'assert_single_writer_available')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.core.protocol_broker', 'ProtocolBroker', 'assert_single_writer_available', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'assert_single_writer_available'))
