import importlib, inspect
mod = importlib.import_module('v0x.engines.visualizer')
fn = getattr(mod, 'safe_embed_json')
assert callable(fn), f'Not callable: safe_embed_json'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.visualizer', 'safe_embed_json', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
