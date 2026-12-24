import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
cls = getattr(mod, 'ArtifactSubmissionResult')
attr = getattr(cls, 'validate_idempotent_replay_invariants')
raw_target = inspect.getattr_static(cls, 'validate_idempotent_replay_invariants')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.core.schemas', 'ArtifactSubmissionResult', 'validate_idempotent_replay_invariants', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'validate_idempotent_replay_invariants'))
