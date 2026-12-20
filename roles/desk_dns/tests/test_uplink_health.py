import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined


TEMPLATES = Path(__file__).resolve().parents[1] / "templates"


class UplinkHealthTest(unittest.TestCase):
    def setUp(self):
        self.templates = Environment(loader=FileSystemLoader(TEMPLATES), undefined=StrictUndefined)
        self.config = dict(inventory_hostname="deskb1x", cluster_ip="10.10.10.11",
                           desk_wifi_uplink_gateway="192.168.1.1")

    @unittest.skipUnless(shutil.which("lua"), "Lua interpreter unavailable")
    def test_dns_tolerates_one_miss_and_peer_requires_a_raw_positive_sample(self):
        lua = self.templates.get_template("maintenance-health.lua.j2").render(**self.config)
        with tempfile.TemporaryDirectory() as directory:
            sample = Path(directory, "local")
            failures = Path(directory, "failures")
            uptime = Path(directory, "uptime")
            script = Path(directory, "health.lua")
            script.write_text(
                "core = { register_fetches = function(name, fn) _G[name] = fn end }\n"
                + lua.replace("/run/desk-uplink/local", str(sample))
                .replace("/run/desk-uplink/failures", str(failures))
                .replace("/proc/uptime", str(uptime))
                + '\nassert(desk_dns_uplink_ready() == (arg[1] == "up"))\n'
                  'assert(desk_uplink_up() == (arg[2] == "up"))\n'
            )
            uptime.write_text("20.50 60.00\n")
            for value, count, dns, peer in [
                (None, None, "down", "down"),
                ("up 20.20\n", "0 20.20\n", "up", "up"),
                ("down 20.20\n", "1 20.20\n", "up", "down"),
                ("up 20.20\n", "0 20.20\n", "up", "up"),
                ("down 20.20\n", "1 20.20\n", "up", "down"),
                ("down 20.20\n", "2 20.20\n", "down", "down"),
                ("down 20.20\n", "3 20.20\n", "down", "down"),
                ("up 15.49\n", "0 15.49\n", "down", "down"),
                ("up 21.00\n", "0 21.00\n", "down", "down"),
                ("up invalid\n", "0 invalid\n", "down", "down"),
                ("up 20.20\n", "x 20.20\n", "down", "up"),
                ("up 20.20\n", "0 20.20\n", "up", "up"),
            ]:
                with self.subTest(value=value, count=count):
                    if value is not None:
                        sample.write_text(value)
                    if count is not None:
                        failures.write_text(count)
                    subprocess.run(["lua", script, dns, peer], check=True)

    def test_only_reserved_doh_health_requests_use_the_gate(self):
        template = self.templates.get_template("backend-haproxy.cfg.j2")
        enabled = template.render(**self.config)
        disabled = template.render(**{**self.config, "desk_wifi_uplink_gateway": ""})
        added = set(enabled.splitlines()) - set(disabled.splitlines())
        self.assertEqual({line for line in added if "http-request" in line}, {
            "    http-request deny deny_status 503 if dns_query dns_health_question !{ lua.desk_dns_uplink_ready -m bool }",
            "    http-request return status 204 if uplink_sample METH_GET { lua.desk_uplink_up -m bool }",
            "    http-request return status 503 if uplink_sample METH_GET",
        })
        self.assertLess(enabled.index("http-request deny unless { src"), enabled.index("acl uplink_sample"))


if __name__ == "__main__":
    unittest.main()
