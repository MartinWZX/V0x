import importlib, inspect
mod = importlib.import_module('v0x.engines.test_runner')
fn = getattr(mod, 'validate_and_parse_command')
assert callable(fn), f'Not callable: validate_and_parse_command'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.test_runner', 'validate_and_parse_command', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
