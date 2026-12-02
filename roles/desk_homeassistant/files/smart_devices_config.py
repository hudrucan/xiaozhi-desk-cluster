"""Stage a public catalog and install smart devices only through stopped-Core hooks."""
import argparse
import json
from pathlib import Path
import shutil
import yaml
from config_journal import atomic, encoded

SOURCE = Path('/etc/desk-homeassistant/smart-devices.json')
COMPONENT = Path('/usr/local/libexec/desk-homeassistant/desk_smart_devices')
FILES = ('__init__.py','manifest.json','model.py','switch.py','config_flow.py','sensor.py','light.py')


def prepare(worker, destination):
    """Read the worker inventory locally; never copy its credentials or device IPs."""
    worker = Path(worker)
    if worker.is_symlink() or not worker.is_file():
        raise ValueError('Worker configuration must be a real file')
    source = json.loads(worker.read_bytes())
    devices = []
    for d in source['devices']:
        capabilities = d.get('capabilities')
        # Legacy step-1 miIO declarations predate public capability descriptors.
        if capabilities is None and d.get('driver') == 'miio':
            capabilities = {'power':{'platform':'switch','kind':'boolean'}}
        public=dict(id=d['id'],area=d.get('area'),name=d.get('name',d['id']),capabilities=capabilities)
        if 'labels' in d:
            public['labels']=d['labels']
        devices.append(public)
    value = dict(version=1,devices=devices)
    # Load the same public validation as Core without importing Home Assistant.
    import importlib.util
    spec = importlib.util.spec_from_file_location('smart_devices_model',COMPONENT/'model.py')
    model = importlib.util.module_from_spec(spec);spec.loader.exec_module(model)
    model.catalog(value)
    destination = Path(destination)
    if destination.is_symlink():
        raise ValueError('Invalid smart devices catalog destination')
    payload = encoded(value)
    if not destination.exists() or destination.read_bytes() != payload:
        atomic(destination,payload)
        return True
    return False


def configure(root, source=None, component=None):
    source = SOURCE if source is None else Path(source)
    component = COMPONENT if component is None else Path(component)
    if source.is_symlink() or component.is_symlink():
        raise ValueError('Invalid smart devices source path')
    if not source.exists():
        return  # Opt-in: no catalog means no change to existing Core generations.
    if source.is_symlink() or not source.is_file():
        raise ValueError('Invalid smart devices catalog source')
    root = Path(root)
    configuration = root/'configuration.yaml'
    target = root/'custom_components/desk_smart_devices'
    storage = root/'.storage'
    for path in (root,root/'custom_components',target,storage,configuration,storage/'desk_smart_devices'):
        if path.is_symlink():
            raise ValueError('Smart devices target must not be a symlink')
    text = configuration.read_text()
    document = yaml.compose(text)
    if not isinstance(document,yaml.MappingNode):
        raise ValueError('Expected YAML mapping')
    keys = [k.value for k,_ in document.value]
    if len(set(keys)) != len(keys):
        raise ValueError('Duplicate Core YAML key')
    for key,value in document.value:
        if key.value == 'desk_smart_devices' and not (value.tag == 'tag:yaml.org,2002:null'
                or isinstance(value,yaml.MappingNode) and not value.value):
            raise ValueError('Existing smart devices configuration conflicts')
    # Validate all sources before touching a stopped generation.
    for name in FILES:
        if (component/name).is_symlink() or not (component/name).is_file() or (target/name).is_symlink():
            raise ValueError('Invalid smart devices component source or target')
    import importlib.util
    spec = importlib.util.spec_from_file_location('smart_devices_model',component/'model.py')
    model = importlib.util.module_from_spec(spec);spec.loader.exec_module(model)
    model.catalog(json.loads(source.read_bytes()))
    target.mkdir(parents=True,exist_ok=True,mode=0o700)
    storage.mkdir(exist_ok=True,mode=0o700)
    for name in FILES:
        shutil.copyfile(component/name,target/name);(target/name).chmod(0o600)
    atomic(storage/'desk_smart_devices',source.read_bytes())
    if 'desk_smart_devices' not in keys:
        atomic(configuration,(text.rstrip()+'\ndesk_smart_devices:\n').encode())


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--prepare',required=True)
    parser.add_argument('--destination',required=True)
    args = parser.parse_args()
    print(json.dumps({'changed':prepare(args.prepare,args.destination)}))
