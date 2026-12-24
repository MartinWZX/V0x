import importlib, inspect
mod = importlib.import_module('v0x.infra.hooks')
fn = getattr(mod, 'post_patch_freeze_gate_hook')
assert callable(fn), f'Not callable: post_patch_freeze_gate_hook'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.infra.hooks', 'post_patch_freeze_gate_hook', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
