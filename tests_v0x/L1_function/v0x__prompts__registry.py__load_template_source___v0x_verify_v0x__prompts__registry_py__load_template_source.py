import importlib, inspect
mod = importlib.import_module('v0x.prompts.registry')
fn = getattr(mod, 'load_template_source')
assert callable(fn), f'Not callable: load_template_source'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.prompts.registry', 'load_template_source', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
