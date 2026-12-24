import importlib, inspect
mod = importlib.import_module('v0x.integrations.mcp_server')
fn = getattr(mod, 'run_mcp_stdio')
assert callable(fn), f'Not callable: run_mcp_stdio'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.integrations.mcp_server', 'run_mcp_stdio', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
