import atexit
import os
import shutil
import tempfile

# Never let tests touch the real project registry (agentforge/projects.py).
_registry_dir = tempfile.mkdtemp(prefix='agentforge-test-registry-')
os.environ['AGENTFORGE_REGISTRY'] = os.path.join(_registry_dir, 'projects.json')
atexit.register(shutil.rmtree, _registry_dir, ignore_errors=True)
