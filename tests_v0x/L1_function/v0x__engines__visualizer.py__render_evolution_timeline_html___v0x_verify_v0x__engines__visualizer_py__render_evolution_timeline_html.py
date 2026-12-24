import importlib, inspect
mod = importlib.import_module('v0x.engines.visualizer')
fn = getattr(mod, 'render_evolution_timeline_html')
assert callable(fn), f'Not callable: render_evolution_timeline_html'
sig = inspect.signature(fn)
print('T1_FN_OK', 'v0x.engines.visualizer', 'render_evolution_timeline_html', str(sig))
print('T1_CALLABLE_CHECK_PASSED', type(fn).__name__)
