import importlib, inspect
mod = importlib.import_module('v0x.core.state_machine')
fn = getattr(mod, '_build_agent_5_comparison_payload')
assert callable(fn), f'Not callable: _build_agent_5_comparison_payload'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.core.state_machine', '_build_agent_5_comparison_payload', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
