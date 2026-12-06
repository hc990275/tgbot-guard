"""Guard the import path against network/package-manager side effects."""
import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parent
APP_TREE = ast.parse((ROOT / 'app.py').read_text('utf-8'))


class RuntimeBootstrapTests(unittest.TestCase):
    def test_application_import_does_not_install_packages(self):
        source = ast.unparse(APP_TREE).lower()
        self.assertNotIn('pip install', source)
        self.assertNotIn('required_packages', source)

    def test_explicit_requirements_cover_runtime_dependencies(self):
        requirements = (ROOT / 'requirements.txt').read_text('utf-8')
        for package in ('aiohttp==', 'httpx==', 'python-telegram-bot==', '-r requirements-rules.txt'):
            self.assertIn(package, requirements)
        self.assertIn('regex==', (ROOT / 'requirements-rules.txt').read_text('utf-8'))

    def test_private_runtime_json_is_ignored_without_ignoring_all_json(self):
        ignored = (ROOT / '.gitignore').read_text('utf-8')
        self.assertIn('ad_keywords.json', ignored)
        self.assertIn('fast_track.json', ignored)
        self.assertNotIn('*.json', ignored)


if __name__ == '__main__':
    unittest.main()
