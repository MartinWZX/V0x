import importlib, inspect
mod = importlib.import_module('v0x.prompts.registry')
fn = getattr(mod, 'get_template_undeclared_variables')
assert callable(fn), f'Not callable: get_template_undeclared_variables'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.prompts.registry', 'get_template_undeclared_variables', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
