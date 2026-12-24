import importlib, inspect
mod = importlib.import_module('v0x.core.state_machine')
cls = getattr(mod, 'V0xStateMachine')
attr = getattr(cls, '_handle_round_failure_or_patch')
raw_target = inspect.getattr_static(cls, '_handle_round_failure_or_patch')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.core.state_machine', 'V0xStateMachine', '_handle_round_failure_or_patch', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, '_handle_round_failure_or_patch'))
