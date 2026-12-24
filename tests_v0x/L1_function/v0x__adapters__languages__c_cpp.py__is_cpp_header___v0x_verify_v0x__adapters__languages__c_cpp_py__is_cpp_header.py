import importlib, inspect
mod = importlib.import_module('v0x.adapters.languages.c_cpp')
fn = getattr(mod, 'is_cpp_header')
assert callable(fn), f'Not callable: is_cpp_header'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.adapters.languages.c_cpp', 'is_cpp_header', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
