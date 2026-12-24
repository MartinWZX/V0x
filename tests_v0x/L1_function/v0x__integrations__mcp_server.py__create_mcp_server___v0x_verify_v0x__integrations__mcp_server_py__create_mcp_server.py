import importlib, inspect
mod = importlib.import_module('v0x.integrations.mcp_server')
fn = getattr(mod, 'create_mcp_server')
assert callable(fn), f'Not callable: create_mcp_server'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.integrations.mcp_server', 'create_mcp_server', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
