import importlib, inspect
mod = importlib.import_module('v0x.infra.worktree_manager')
cls = getattr(mod, 'WorktreeChangeReport')
assert inspect.isclass(cls), f'Not a class: WorktreeChangeReport'
mro_names = [c.__name__ for c in cls.__mro__[:4]]
print('T2_TYPE_OK', 'v0x.infra.worktree_manager', 'WorktreeChangeReport', len(dir(cls)))
print('T2_MRO_OK', ','.join(mro_names))
