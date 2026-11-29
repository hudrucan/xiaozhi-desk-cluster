"""Core and worker retain their pip path and reject broken release links."""
from pathlib import Path
import subprocess
import tempfile
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROOTS = ['/opt/xiaozhi-core', '/opt/xiaozhi-worker-tts', '/opt/xiaozhi-worker']


class VenvGuard(unittest.TestCase):
    def test_both_roles_guard_only_xiaozhi_roots_and_fail_on_broken_paths(self):
        for role in ['core', 'worker']:
            with self.subTest(role=role), tempfile.TemporaryDirectory() as directory:
                path = 'roles/xiaozhi_' + role + '/tasks/main.yml'
                text = (ROOT / path).read_text()
                tasks = yaml.safe_load(text)
                guard = tasks[-1]['block'][-1] if role == 'core' else tasks[-1]
                self.assertEqual(guard['name'], 'Require no dangling Xiaozhi links after deployment')
                self.assertEqual(guard['when'], 'not ansible_check_mode')
                self.assertIs(guard['changed_when'], False)
                shell = guard['ansible.builtin.shell']
                self.assertIn('for root in ' + ' '.join(ROOTS) + '; do', shell)
                self.assertIn('find "$root" -maxdepth 4 -xtype l', shell)
                original = subprocess.check_output(['git', 'show', 'HEAD:' + path], cwd=ROOT, text=True)
                self.assertTrue(text.startswith(original.rstrip() + '\n\n'))
                condition = jinja2.Environment().compile_expression(guard['failed_when'])
                local = shell.replace('/opt/', directory + '/')
                result = subprocess.run(['sh', '-c', local], text=True, capture_output=True, check=True)
                self.assertFalse(condition(xiaozhi_dangling_links=dict(rc=result.returncode, stdout=result.stdout)))
                venv = Path(directory) / 'xiaozhi-core/releases/current/venv'
                venv.parent.mkdir(parents=True)
                venv.symlink_to(Path(directory) / 'deleted/venv')
                result = subprocess.run(['sh', '-c', local], text=True, capture_output=True, check=True)
                self.assertEqual(result.stdout.strip(), str(venv))
                self.assertTrue(condition(xiaozhi_dangling_links=dict(rc=0, stdout=result.stdout)))
                self.assertTrue(condition(xiaozhi_dangling_links=dict(rc=1, stdout='')))
                venv.unlink(); venv.symlink_to(venv.parent, target_is_directory=True)
                result = subprocess.run(['sh', '-c', local], text=True, capture_output=True, check=True)
                self.assertFalse(condition(xiaozhi_dangling_links=dict(rc=0, stdout=result.stdout)))


if __name__ == '__main__':
    unittest.main()
