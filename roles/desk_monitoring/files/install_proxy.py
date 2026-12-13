#!/usr/bin/env python3
"""Validate the complete HAProxy candidate before a graceful monitoring-only reload."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

HTTPS_BEGIN = '# BEGIN DESK HTTPS\n'
HTTPS_END = '# END DESK HTTPS\n'
HTTPS_PREPARED = HTTPS_BEGIN + '# Local listeners prepared; public TLS is not enabled.\n' + HTTPS_END
SINGBOX_PARTS = ('REQUESTS', 'ROUTE', 'BACKEND')
SINGBOX_ROUTE_BEGIN = '# BEGIN DESK SINGBOX ROUTE\n'


def singbox_blocks(config):
    parts = {}
    for name in SINGBOX_PARTS:
        start, end = f'# BEGIN DESK SINGBOX {name}\n', f'# END DESK SINGBOX {name}\n'
        blocks = re.findall(r'^' + start + r'.*?^' + end, config, re.M | re.S)
        if len(blocks) > 1 or config.count(start) != len(blocks) or config.count(end) != len(blocks):
            raise ValueError('Malformed sing-box boundary')
        if blocks:
            parts[name] = blocks[0]
    if parts and len(parts) != len(SINGBOX_PARTS):
        raise ValueError('Incomplete sing-box ingress')
    return parts


def singbox_candidate(current, parts):
    for block in singbox_blocks(current).values():
        current = current.replace(block, '')
    if not parts:
        return current
    front = r'(^frontend xiaozhi_settings\n(?:    option [^\n]+\n)*    bind [^\n]+\n)'
    current, count = re.subn(front, lambda match: match[0] + parts['REQUESTS'],
                             current, flags=re.M)
    anchor = '    default_backend xiaozhi_control_planes\n'
    if count != 1 or current.count(anchor) != 1:
        raise ValueError('Unexpected Settings frontend')
    current = current.replace(anchor, parts['ROUTE'] + anchor)
    # Keep the HTTPS activation last, as on other ingress updates.
    active = https_fragment(current)
    if active:
        return current.replace(active, parts['BACKEND'] + active)
    return current.rstrip() + '\n\n' + parts['BACKEND']


def order_camera_request(config):
    # Migrate the old generated HA fragment when a partial install reuses it.
    return re.sub(
        r'((?:    use_backend desk_camera_delivery_[^\n]+\n)+)'
        r'(    http-request deny if \{ path_beg /desk-camera-media/ \} [^\n]+\n)'
        r'(?=    default_backend desk_homeassistant_core\n)',
        r'\2\1', config)


def https_fragment(config):
    config = config.rstrip() + '\n'
    blocks = re.findall(r'^# BEGIN DESK HTTPS\n.*?^# END DESK HTTPS\n', config,
                        flags=re.MULTILINE | re.DOTALL)
    if len(blocks) > 1 or config.count(HTTPS_BEGIN) != len(blocks) or config.count(HTTPS_END) != len(blocks):
        raise ValueError('Malformed HTTPS boundary')
    return blocks[0] if blocks else ''


def https_candidate(current, fragment=None):
    """Local, permissioned PROXY sockets reuse each frontend's unchanged src ACL.

    None retains activation; an empty fragment explicitly rolls it back. HTTP
    clients cannot send PROXY headers to the existing TCP binds. Caddy owns the
    sockets, and the second ntfy hop accepts identity only from cluster peers.
    """
    current = order_camera_request(current.rstrip() + '\n')
    active = https_fragment(current) if fragment is None else fragment.rstrip() + '\n' if fragment else ''
    if active and (https_fragment(active) != active or ('frontend desk_https\n' not in active and active != HTTPS_PREPARED)):
        raise ValueError('Invalid HTTPS fragment')
    current = re.sub(r'^# BEGIN DESK HTTPS\n.*?^# END DESK HTTPS\n', '', current,
                     flags=re.MULTILINE | re.DOTALL)
    current = re.sub(r'^# BEGIN DESK HTTPS [A-Z]+\n.*?^# END DESK HTTPS [A-Z]+\n', '', current,
                     flags=re.MULTILINE | re.DOTALL)
    # Undo only our ntfy identity guard before rebuilding it.
    current = current.replace('    http-request set-header X-Forwarded-For %[src] unless { var(txn.desk_https) -m bool }\n',
                              '    http-request set-header X-Forwarded-For %[src]\n')
    if not active:
        return current.rstrip() + '\n'
    for frontend, name, readiness in [('xiaozhi_settings', 'cluster', None), ('desk_ntfy_vip', 'ntfy', '/ready'), ('desk_homeassistant_ui', 'ha', '/api/desk_cluster/ready')]:
        pattern = r'(^frontend ' + frontend + r'\n(?:(?!^(?:frontend|backend|listen) ).*\n)*?    bind [^\n]+\n)'
        extra = (f'# BEGIN DESK HTTPS {name.upper()}\n'
                 f'    bind /run/haproxy/desk-https-{name}.sock user desk-caddy group desk-caddy mode 600 accept-proxy\n'
                 '    http-request set-var(txn.desk_https_health) bool(true) if { fc_rcvd_proxy } { src 10.10.10.11 10.10.10.12 10.10.10.13 } { method GET } { path /__desk_https_health }\n')
        if readiness:
            # Application readiness retains its existing source ACL boundary.
            extra += ('    http-response set-log-level silent if { var(txn.desk_https_health) -m bool } { status 200 }\n'
                      f'    http-request set-path {readiness} if {{ var(txn.desk_https_health) -m bool }}\n'
                      '    http-request set-src ipv4(127.0.0.1) if { var(txn.desk_https_health) -m bool }\n')
        else:
            # Cluster ingress health ends at this frontend, independently of
            # Dashboard state. Public binds never accept PROXY headers.
            extra += ('    http-request deny deny_status 404 if { path /__desk_https_health } !{ var(txn.desk_https_health) -m bool }\n'
                      # Local returns bypass http-response rules. Keep this beside its fixed 200 reply.
                      '    http-request set-log-level silent if { var(txn.desk_https_health) -m bool }\n'
                      '    http-request return status 200 content-type text/plain string ok if { var(txn.desk_https_health) -m bool }\n')
        extra += (
                 '    http-request del-header Forwarded\n'
                 '    http-request del-header X-Real-IP\n'
                 '    http-request del-header CF-Connecting-IP\n'
                 '    http-request del-header True-Client-IP\n'
                 '    http-request set-header X-Forwarded-For %[src] if { fc_rcvd_proxy }\n'
                 '    http-request set-header X-Forwarded-Proto https if { fc_rcvd_proxy }\n'
                 '    http-request set-header X-Forwarded-Host %[req.hdr(Host)] if { fc_rcvd_proxy }\n'
                 '    http-request del-header X-Forwarded-Host unless { fc_rcvd_proxy }\n'
                 '    http-request del-header X-Forwarded-Proto unless { fc_rcvd_proxy }\n'
                 '    http-request del-header X-Forwarded-For unless { fc_rcvd_proxy }\n')
        extra += f'# END DESK HTTPS {name.upper()}\n'
        current, count = re.subn(pattern, lambda m: m[0] + extra, current, count=1, flags=re.MULTILINE)
        if count != 1: raise ValueError('Expected HTTPS upstream frontend: ' + frontend)
    node = 'frontend desk_ntfy_node\n'
    if current.count(node) != 1: raise ValueError('Expected private ntfy boundary')
    # src here is the immediate HAProxy peer, not the original public client.
    guard = ('# BEGIN DESK HTTPS IDENTITY\n'
             '    http-request set-var(txn.desk_https) bool(true) if { src 10.10.10.11 10.10.10.12 10.10.10.13 } { req.hdr(X-Forwarded-Proto) -m str https } { req.hdr_cnt(X-Forwarded-For) eq 1 } { req.hdr_ip(X-Forwarded-For) -m found }\n'
             '# END DESK HTTPS IDENTITY\n')
    start = current.index(node)
    identity = '    http-request set-header X-Forwarded-For %[src]\n'
    index = current.find(identity, start)
    if index < 0: raise ValueError('Expected native ntfy identity boundary')
    current = current[:index] + guard + current[index:].replace(identity,
        '    http-request set-header X-Forwarded-For %[src] unless { var(txn.desk_https) -m bool }\n', 1)
    return current.rstrip() + '\n\n' + active


def full_candidate(current, rendered):
    """Retain separately installed HTTPS and sing-box routes on full reruns."""
    installed = singbox_blocks(current)
    if installed and not singbox_blocks(rendered):
        rendered = singbox_candidate(rendered, installed)
    return https_candidate(rendered, https_fragment(current)) if https_fragment(current) else order_camera_request(rendered)

POLL_LOGGING = ('    http-request set-var(txn.desk_poll) bool(true) if { path_beg /api/ } or { path_reg ^/[^/]+/api/ }\n'
                '    http-response set-log-level silent if { var(txn.desk_poll) -m bool } { status 200:299 }\n')


ROUTE = '''# BEGIN DESK MONITORING ROUTE
    http-request redirect location /monitor/ code 302 if { path /monitor }
    use_backend desk_monitoring_hubs if { path_beg /monitor/ }
# END DESK MONITORING ROUTE
'''


DNS_ROUTE = r'''# BEGIN DESK DNS UI ROUTE
    http-request deny unless { src 192.168.1.0/24 127.0.0.1 } or !{ path_beg /dns /monitor } !{ path / }
    http-request return status 200 content-type text/html file /etc/desk-ui/index.html if { path / }
    http-request redirect location /xiaozhi/ code 302 if { path /xiaozhi /settings /settings/ }
    # Bootstrap /xiaozhi/ota/ keeps its existing public transport path.
    http-request replace-path ^/xiaozhi/(.*)$ /settings/\1 if { path_beg /xiaozhi/ } !{ path_beg /xiaozhi/ota }
    http-request redirect location /dns/ code 302 if { path /dns }
    http-request redirect location /monitor/ code 302 if { path /monitor }
    use_backend desk_adguard_ui if { path_beg /dns/ }
# END DESK DNS UI ROUTE
'''


def update_monitoring_backend(current, backend):
    """Update an installed mount without recomposing shared UI rules."""
    anchor = (SINGBOX_ROUTE_BEGIN if singbox_blocks(current)
              else '    default_backend xiaozhi_control_planes\n')
    settings, separator, rest = current.partition(anchor)
    # An initial mount still goes through the route composer.
    if (not separator or anchor in rest
            or '    use_backend desk_monitoring_hubs if { path_beg /monitor/ }\n' not in settings):
        return None
    begin, end = '# BEGIN DESK MONITORING BACKEND\n', '# END DESK MONITORING BACKEND\n'
    updated, count = re.subn('^' + begin + '.*?^' + end,
                             lambda _: begin + backend.rstrip() + '\n' + end,
                             rest, flags=re.M | re.S)
    if count != 1:
        return None
    if POLL_LOGGING not in settings:
        # Retain the polling log policy on installations predating it. The
        # first DNS/monitoring route marker begins the request-rule block.
        marker = ('# BEGIN DESK DNS UI ROUTE\n' if '# BEGIN DESK DNS UI ROUTE\n' in settings
                  else '# BEGIN DESK MONITORING ROUTE\n')
        settings = settings.replace(marker, marker + POLL_LOGGING, 1)
    return settings + separator + updated


def candidate(current, backend, dns_backend=None, dashboard_backend=None, vpn_backend=None, network_backend=None, ntfy_config=None, https_config=None):
    retained_https = https_fragment(current)
    if https_config == HTTPS_PREPARED and retained_https:
        https_config = None  # Preparation reruns never withdraw :443.
    if all(fragment is None for fragment in (dns_backend, dashboard_backend, vpn_backend, network_backend, ntfy_config)):
        updated = update_monitoring_backend(current, backend)
        if updated is not None:
            return https_candidate(updated, https_config) if https_config is not None else order_camera_request(updated)
    if retained_https:
        if https_config is None: https_config = retained_https
        current = current.replace(retained_https, '').rstrip() + '\n'
    if ntfy_config is not None:
        current = re.sub(r'^# BEGIN DESK NTFY\n.*?^# END DESK NTFY\n', '', current, flags=re.MULTILINE | re.DOTALL)
        current = current.rstrip() + '\n' + ntfy_config.rstrip() + '\n'
    if network_backend is None:
        retained = re.search(r'^# BEGIN DESK NETWORK BACKEND\n(.*?)^# END DESK NETWORK BACKEND\n', current, flags=re.MULTILINE | re.DOTALL)
        if retained: network_backend = retained.group(1)
    for name in ('ROUTE', 'BACKEND'):
        current = re.sub(r'^# BEGIN DESK NETWORK ' + name + r'\n.*?^# END DESK NETWORK ' + name + r'\n', '', current, flags=re.MULTILINE | re.DOTALL)
    if vpn_backend is None:
        retained = re.search(r'^# BEGIN DESK VPN UI BACKEND\n(.*?)^# END DESK VPN UI BACKEND\n', current, flags=re.MULTILINE | re.DOTALL)
        if retained: vpn_backend = retained.group(1)
    for name in ('ROUTE','BACKEND'):
        current = re.sub(r'^# BEGIN DESK VPN UI ' + name + r'\n.*?^# END DESK VPN UI ' + name + r'\n','',current,flags=re.MULTILINE | re.DOTALL)
    if dashboard_backend is None:
        retained = re.search(r'^# BEGIN DESK DASHBOARD BACKEND\n(.*?)^# END DESK DASHBOARD BACKEND\n', current, flags=re.MULTILINE | re.DOTALL)
        if retained:
            dashboard_backend = retained.group(1)
    current = re.sub(r'^# BEGIN DESK DASHBOARD BACKEND\n.*?^# END DESK DASHBOARD BACKEND\n', '', current, flags=re.MULTILINE | re.DOTALL)
    if dns_backend is None:
        retained = re.search(r'^# BEGIN DESK DNS UI BACKEND\n(.*?)^# END DESK DNS UI BACKEND\n', current, flags=re.MULTILINE | re.DOTALL)
        if retained:
            dns_backend = retained.group(1)
    for name in ('ROUTE', 'BACKEND'):
        current = re.sub(r'^# BEGIN DESK MONITORING ' + name + r'\n.*?^# END DESK MONITORING ' + name + r'\n', '', current,
                         flags=re.MULTILINE | re.DOTALL)
    if dns_backend is not None:
        for name in ('ROUTE', 'BACKEND'):
            current = re.sub(r'^# BEGIN DESK DNS UI ' + name + r'\n.*?^# END DESK DNS UI ' + name + r'\n', '', current, flags=re.MULTILINE | re.DOTALL)
    if current.count('    default_backend xiaozhi_control_planes\n') != 1:
        raise ValueError('Unexpected Settings frontend')
    anchor = (SINGBOX_ROUTE_BEGIN if singbox_blocks(current)
              else '    default_backend xiaozhi_control_planes\n')
    route = ROUTE.replace('    http-request redirect location /monitor/ code 302 if { path /monitor }\n', '') if dns_backend is not None else ROUTE
    dns_route = DNS_ROUTE
    # Capture the original method/path before any backend rewrites. Keep the
    # response action inside a managed route boundary already excluded by ui_guard.
    if dns_backend is not None:
        dns_route = dns_route.replace('# BEGIN DESK DNS UI ROUTE\n', '# BEGIN DESK DNS UI ROUTE\n' + POLL_LOGGING)
    else:
        route = route.replace('# BEGIN DESK MONITORING ROUTE\n', '# BEGIN DESK MONITORING ROUTE\n' + POLL_LOGGING)
    if dashboard_backend is not None:
        dns_route = dns_route.replace('!{ path_beg /dns /monitor }', '!{ path_beg /dns /monitor /aquarium /aquarium-view.js /cameras /cameras-view.js /api/cluster/aquarium /api/cluster/status /api/cluster/panel /api/cluster/operations }')
        dns_route = dns_route.replace('    http-request return status 200 content-type text/html file /etc/desk-ui/index.html if { path / }\n', '')
        dns_route = dns_route.replace('    use_backend desk_adguard_ui', '    use_backend desk_dashboard if { path / /aquarium /aquarium-view.js /cameras /cameras-view.js /api/cluster/aquarium /api/cluster/aquarium/toggle /api/cluster/aquarium/feeder /api/cluster/aquarium/water /api/cluster/status /api/cluster/panel /favicon.ico /favicon.svg /favicon-aqua.svg /manifest.webmanifest /apple-touch-icon.png /icon-192.png /icon-512.png /icon-square.svg } or { path_beg /cameras/api/ /cameras/vendor/ /api/cluster/aquarium/water/ }\n    use_backend desk_adguard_ui')
    if dashboard_backend is not None and 'backend desk_node_control\n' in dashboard_backend:
        dns_route = dns_route.replace('    use_backend desk_dashboard',
            '    use_backend desk_node_control if { path /api/cluster/operations /api/cluster/operations/prepare /api/cluster/operations/reboot /api/cluster/operations/resume /api/cluster/operations/xiaozhi-power /api/cluster/operations/xiaozhi-power/prepare }\n    use_backend desk_dashboard')
    if vpn_backend is not None:
        dns_route = dns_route.replace('path_beg /dns /monitor', 'path_beg /dns /monitor /vpn')
    if network_backend is not None:
        dns_route = dns_route.replace('path_beg /dns /monitor', 'path_beg /dns /monitor /network')
    network_route = ('# BEGIN DESK NETWORK ROUTE\n    http-request redirect location /network/ code 302 if { path /network }\n    use_backend desk_network if { path_beg /network/ }\n# END DESK NETWORK ROUTE\n') if network_backend is not None else ''
    vpn_route = ('# BEGIN DESK VPN UI ROUTE\n    http-request redirect location /vpn/ code 302 if { path /vpn }\n    use_backend desk_vpn_ui if { path_beg /vpn/ }\n# END DESK VPN UI ROUTE\n') if vpn_backend is not None else ''
    requests, switches = [], []
    for block in (network_route, vpn_route, dns_route if dns_backend is not None else '', route):
        if not block:
            continue
        begin, *rules, end = block.splitlines(keepends=True)
        for target, switching in ((requests, False), (switches, True)):
            lines = [line for line in rules if line.startswith('    use_backend ') == switching]
            if lines:
                target.extend((begin, *lines, end))
    updated = current.replace(anchor, ''.join(requests + switches) + anchor) + (
        '# BEGIN DESK MONITORING BACKEND\n' + backend.rstrip() + '\n# END DESK MONITORING BACKEND\n')
    if dns_backend is not None:
        updated += '# BEGIN DESK DNS UI BACKEND\n' + dns_backend.rstrip() + '\n# END DESK DNS UI BACKEND\n'
    if dashboard_backend is not None:
        updated += '# BEGIN DESK DASHBOARD BACKEND\n' + dashboard_backend.rstrip() + '\n# END DESK DASHBOARD BACKEND\n'
    if vpn_backend is not None:
        updated += '# BEGIN DESK VPN UI BACKEND\n' + vpn_backend.rstrip() + '\n# END DESK VPN UI BACKEND\n'
    if network_backend is not None:
        updated += '# BEGIN DESK NETWORK BACKEND\n' + network_backend.rstrip() + '\n# END DESK NETWORK BACKEND\n'
    return https_candidate(updated, https_config) if https_config is not None or https_fragment(updated) else order_camera_request(updated)


def install(backend=None, dns_backend=None, reload_page=False, dashboard_backend=None, vpn_backend=None, network_backend=None, ntfy_config=None, https_config=None, full_config=None, validate_only=False, defer_reload=False, singbox_config=None):
    path = Path('/etc/haproxy/haproxy.cfg')
    current = path.read_text()
    if singbox_config is not None:
        parts = singbox_blocks(singbox_config.rstrip() + '\n')
        if not parts:
            raise ValueError('Empty sing-box candidate')
        updated = singbox_candidate(current, parts)
    elif full_config is not None:
        updated = full_candidate(current, full_config)
    else:
        updated = candidate(current, backend, dns_backend, dashboard_backend, vpn_backend,
                            network_backend, ntfy_config, https_config)
    if current == updated and not reload_page and not validate_only:
        return False
    # This cluster already runs MQTT through the same master. Never validate only HTTP.
    mqtt = Path('/etc/haproxy/xiaozhi-mqtt.cfg')
    if not mqtt.is_file() and full_config is None:
        raise ValueError('Expected MQTT fragment unavailable')
    unit = subprocess.check_output(['systemctl', 'show', 'haproxy', '--property=ExecStart', '--property=ExecReload'], text=True, timeout=5)
    if mqtt.is_file() and not all(any(line.startswith(prop + '=') and str(path) in line and str(mqtt) in line
                                     for line in unit.splitlines()) for prop in ('ExecStart', 'ExecReload')):
        raise ValueError('Unexpected HAProxy composition')
    fd, temporary = tempfile.mkstemp(prefix='.monitoring-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as output:
            output.write(updated)
        subprocess.run(['/usr/sbin/haproxy', '-c', '-f', temporary] + (['-f', str(mqtt)] if mqtt.is_file() else []),
                       check=True, capture_output=True, timeout=10)
        if validate_only: return False
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
        # Foundation bootstrap may not have a running HAProxy yet. Active ingress
        # always reloads transactionally here, including full Ansible reruns.
        if defer_reload and subprocess.run(['systemctl', 'is-active', '--quiet', 'haproxy'],
                                            capture_output=True, timeout=5).returncode != 0:
            return True
        try:
            subprocess.run(['systemctl', 'reload', 'haproxy'], check=True, capture_output=True, timeout=15)
        except subprocess.SubprocessError:
            path.write_text(current)
            subprocess.run(['systemctl', 'reload', 'haproxy'], check=True, capture_output=True, timeout=15)
            raise
        return True
    finally:
        if Path(temporary).exists():
            Path(temporary).unlink()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--backend')
    parser.add_argument('--dns-backend')
    parser.add_argument('--reload-page', action='store_true')
    parser.add_argument('--dashboard-backend')
    parser.add_argument('--vpn-backend')
    parser.add_argument('--network-backend')
    parser.add_argument('--ntfy-config')
    parser.add_argument('--https-config')
    parser.add_argument('--remove-https', action='store_true')
    parser.add_argument('--prepare-https', action='store_true')
    parser.add_argument('--full-config')
    parser.add_argument('--singbox-config')
    parser.add_argument('--validate-only', action='store_true')
    parser.add_argument('--defer-reload', action='store_true')
    args = parser.parse_args()
    try:
        if sum(bool(item) for item in (args.backend, args.full_config, args.singbox_config)) != 1:
            raise ValueError('Expected a monitoring, full, or sing-box candidate')
        if sum([args.remove_https, args.prepare_https, bool(args.https_config)]) > 1: raise ValueError('Conflicting HTTPS operations')
        if not args.backend and (args.remove_https or args.prepare_https or args.https_config): raise ValueError('Use the explicit HTTPS operation separately')
        https = '' if args.remove_https else HTTPS_PREPARED if args.prepare_https else Path(args.https_config).read_text() if args.https_config else None
        changed = install(Path(args.backend).read_text() if args.backend else None, Path(args.dns_backend).read_text() if args.dns_backend else None, args.reload_page, Path(args.dashboard_backend).read_text() if args.dashboard_backend else None, Path(args.vpn_backend).read_text() if args.vpn_backend else None, Path(args.network_backend).read_text() if args.network_backend else None, Path(args.ntfy_config).read_text() if args.ntfy_config else None, https, Path(args.full_config).read_text() if args.full_config else None, args.validate_only, args.defer_reload,
                          singbox_config=Path(args.singbox_config).read_text() if args.singbox_config else None)
        print('changed' if changed else 'unchanged')
    except Exception:
        raise SystemExit('Monitoring HAProxy candidate failed; existing routing retained')
