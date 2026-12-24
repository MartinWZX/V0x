import importlib, inspect
mod = importlib.import_module('v0x.prompts.registry')
fn = getattr(mod, 'render_prompt_template')
assert callable(fn), f'Not callable: render_prompt_template'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.prompts.registry', 'render_prompt_template', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
