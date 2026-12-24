import importlib, inspect
mod = importlib.import_module('v0x.cli')
fn = getattr(mod, 'mcp_serve_cmd')
assert callable(fn), f'Not callable: mcp_serve_cmd'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.cli', 'mcp_serve_cmd', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
