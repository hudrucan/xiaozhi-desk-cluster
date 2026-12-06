"""Offline checks for entrypoint, inventory and controller path resolution."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml
from ansible import constants
from ansible.inventory.manager import InventoryManager
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar
from ansible.vars.manager import VariableManager

ROOT = Path(__file__).resolve().parents[1]


class PlaybookLayoutTests(unittest.TestCase):
    def inventory_vars(self, inventory, hostname):
        loader = DataLoader()
        loader.set_basedir(str(ROOT))
        inventory = InventoryManager(loader=loader, sources=[str(ROOT / inventory)])
        variables = VariableManager(loader=loader, inventory=inventory)
        return loader, variables.get_vars(host=inventory.get_host(hostname))

    def test_root_entrypoints_and_role_search(self):
        self.assertEqual({p.name for p in ROOT.glob('*.yml')}, {'site.yml', 'bootstrap.yml'})
        self.assertIn(str(ROOT / 'roles'), constants.DEFAULT_ROLES_PATH)

    def test_controller_delegation_keeps_original_inventory_root(self):
        loader, values = self.inventory_vars('inventory.ini', 'deskb1x')
        # A delegated localhost has no inventory_dir. Resolve from the original host.
        variables = {
            'inventory_hostname': 'deskb1x',
            'hostvars': {'deskb1x': {'inventory_dir': values['inventory_dir']}},
            'desk_repo_root': values['desk_repo_root'],
        }
        result = Templar(loader=loader, variables=variables).template(values['desk_repo_root'])
        self.assertEqual(Path(result), ROOT)

    def test_pi_inventory_discovers_adjacent_host_vars(self):
        _, values = self.inventory_vars('playbooks/pi-panel/inventory.ini', 'zerow')
        expected = yaml.safe_load((ROOT / 'playbooks/pi-panel/host_vars/zerow.yml').read_text())
        for key, value in expected.items():
            self.assertEqual(values[key], value, key)
        self.assertEqual(values['desk_pi_panel_enabled'], 'true')
        self.assertNotIn('deskboxes', values['group_names'])

    @unittest.skipUnless(shutil.which('ansible-playbook'), 'Ansible required')
    def test_cluster_inventory_enables_power_for_page_and_controller(self):
        def render(role, template):
            path = ROOT / 'roles' / role / 'templates' / template
            return f'lookup("ansible.builtin.template", "{path}", convert_data=False)'

        page = render('desk_ui', 'index.html.j2')
        config = render('desk_node_control', 'config.json.j2')
        service = render('desk_node_control', 'desk-node-control.service.j2')
        play = {
            'hosts': 'deskboxes', 'connection': 'local', 'gather_facts': False,
            'vars': {
                'dashboard_members': [], 'desk_dashboard_port': 8010,
                'node_control_key': 'a' * 64,
                'node_control_public_host': {'stdout': '192.168.1.186'},
                'xiaozhi_power_publishers': {'xiaozhi_power': 'b' * 32},
            },
            'tasks': [{'ansible.builtin.assert': {'that': [
                'desk_xiaozhi_power_enabled is sameas true',
                f"""'id="xiaozhi-power-toggle"' in {page}""",
                f'({config} | from_json).xiaozhi_power_enabled is sameas true',
                f"'ReadWritePaths=/run/systemd/system' in {service}",
            ]}}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / 'power.yml'
            fixture.write_text(yaml.safe_dump([play]))
            env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(Path(tmp) / 'ansible'), ANSIBLE_NOCOLOR='1')
            result = subprocess.run(
                ['ansible-playbook', '-i', str(ROOT / 'inventory.ini'), str(fixture)],
                env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for host in ('deskb1x', 'deskb2x', 'deskb3x'):
                self.assertIn(f'ok: [{host}]', result.stdout)

    @unittest.skipUnless(shutil.which('ansible-playbook'), 'Ansible required')
    def test_node_control_preflight_accepts_only_documented_tag_modes(self):
        play = yaml.safe_load((ROOT / 'playbooks/dashboard/node-control.yml').read_text())[0]
        play = dict(play, become=False, pre_tasks=play['pre_tasks'][:1], roles=[])
        play['vars'] = {'desk_node_control_enabled': True}
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / 'tags.yml'
            fixture.write_text(yaml.safe_dump([play]))
            inventory = Path(tmp) / 'inventory.ini'
            inventory.write_text('[deskboxes]\ndeskb1x\ndeskb2x\ndeskb3x\n')
            env = dict(os.environ, ANSIBLE_LOCAL_TEMP=str(Path(tmp) / 'ansible'), ANSIBLE_NOCOLOR='1')
            gate = 'xiaozhi_power_boot_gate'
            for args, allowed in [
                (['--skip-tags', gate], True),
                (['--tags', gate], True),
                ([], False),
                (['--tags', gate, '--skip-tags', gate], False),
            ]:
                with self.subTest(args=args):
                    result = subprocess.run(
                        ['ansible-playbook', '-c', 'local', '-i', str(inventory), str(fixture), *args],
                        env=env, capture_output=True, text=True, timeout=30,
                    )
                    output = result.stdout + result.stderr
                    self.assertEqual(result.returncode == 0, allowed, output)
                    expected = ('ok: [deskb3x]' if allowed else
                                play['pre_tasks'][0]['ansible.builtin.assert']['fail_msg'])
                    self.assertIn(expected, output)

    def test_static_imports_and_vault_paths_exist(self):
        def check(value, parent):
            if isinstance(value, dict):
                for key, item in value.items():
                    if key in ('ansible.builtin.import_playbook', 'ansible.builtin.import_tasks'):
                        self.assertIsInstance(item, str)
                        self.assertNotIn('{{', item, 'Static imports must resolve before host variables')
                        self.assertTrue((parent / item).is_file(), (parent, item))
                    elif key == 'vars_files':
                        for filename in item:
                            self.assertTrue((parent / filename).is_file(), (parent, filename))
                    check(item, parent)
            elif isinstance(value, list):
                for item in value:
                    check(item, parent)

        for path in [ROOT / 'site.yml', ROOT / 'bootstrap.yml', *ROOT.joinpath('playbooks').rglob('*.yml')]:
            with self.subTest(path=path.relative_to(ROOT)):
                check(yaml.safe_load(path.read_text()), path.parent)


if __name__ == '__main__':
    unittest.main()
