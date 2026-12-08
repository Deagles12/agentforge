import os
import unittest
from pathlib import Path

from agentforge import projects


class RegistryEnvTests(unittest.TestCase):
    def test_tests_use_a_temp_registry_not_the_real_one(self):
        file = projects.registry_file()
        self.assertEqual(file, Path(os.environ['AGENTFORGE_REGISTRY']))
        self.assertNotIn('workspace', file.parts)

    def test_env_override_is_honoured(self):
        old = os.environ['AGENTFORGE_REGISTRY']
        os.environ['AGENTFORGE_REGISTRY'] = str(Path(old).parent / 'other.json')
        try:
            self.assertEqual(projects.registry_file().name, 'other.json')
        finally:
            os.environ['AGENTFORGE_REGISTRY'] = old
