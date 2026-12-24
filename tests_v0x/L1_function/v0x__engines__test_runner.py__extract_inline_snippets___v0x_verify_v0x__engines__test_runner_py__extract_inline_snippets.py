import importlib, inspect
mod = importlib.import_module('v0x.engines.test_runner')
fn = getattr(mod, 'extract_inline_snippets')
assert callable(fn), f'Not callable: extract_inline_snippets'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.test_runner', 'extract_inline_snippets', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
