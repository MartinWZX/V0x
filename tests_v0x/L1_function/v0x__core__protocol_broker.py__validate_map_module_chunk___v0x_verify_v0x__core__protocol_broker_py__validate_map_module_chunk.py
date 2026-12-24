import importlib, inspect
mod = importlib.import_module('v0x.core.protocol_broker')
fn = getattr(mod, 'validate_map_module_chunk')
assert callable(fn), f'Not callable: validate_map_module_chunk'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.protocol_broker', 'validate_map_module_chunk', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
