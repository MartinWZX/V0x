import importlib, inspect
mod = importlib.import_module('v0x.infra.hooks')
fn = getattr(mod, 'post_strip_syntax_hook')
assert callable(fn), f'Not callable: post_strip_syntax_hook'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.hooks', 'post_strip_syntax_hook', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
