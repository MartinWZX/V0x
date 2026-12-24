import importlib, inspect
mod = importlib.import_module('v0x.engines.visualizer')
fn = getattr(mod, 'render_interactive_mindmap_html')
assert callable(fn), f'Not callable: render_interactive_mindmap_html'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.visualizer', 'render_interactive_mindmap_html', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
