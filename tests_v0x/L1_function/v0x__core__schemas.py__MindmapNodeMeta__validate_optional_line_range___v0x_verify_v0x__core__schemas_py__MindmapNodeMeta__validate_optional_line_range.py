import importlib, inspect
mod = importlib.import_module('v0x.core.schemas')
cls = getattr(mod, 'MindmapNodeMeta')
attr = getattr(cls, 'validate_optional_line_range')
raw_target = inspect.getattr_static(cls, 'validate_optional_line_range')
if isinstance(raw_target, property):
    assert callable(raw_target.fget)
elif isinstance(raw_target, (staticmethod, classmethod)):
    assert callable(raw_target.__func__)
else:
    assert callable(attr)
print('T1_METHOD_OK', 'v0x.core.schemas', 'MindmapNodeMeta', 'validate_optional_line_range', type(raw_target).__name__)
print('T1_ATTR_CHECK_PASSED', hasattr(cls, 'validate_optional_line_range'))
