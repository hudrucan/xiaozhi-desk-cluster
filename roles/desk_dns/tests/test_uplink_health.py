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
    def test_probe_rejects_down_unknown_and_stale_samples(self):
        lua = self.templates.get_template("maintenance-health.lua.j2").render(**self.config)
        with tempfile.TemporaryDirectory() as directory:
            sample = Path(directory, "local")
            uptime = Path(directory, "uptime")
            script = Path(directory, "health.lua")
            script.write_text(
                "core = { register_fetches = function(name, fn) _G[name] = fn end }\n"
                + lua.replace("/run/desk-uplink/local", str(sample)).replace("/proc/uptime", str(uptime))
                + '\nassert(desk_uplink_up() == (arg[1] == "up"))\n'
            )
            uptime.write_text("20.50 60.00\n")
            for value, expected in [(None, "down"), ("up 20.20\n", "up"), ("down 20.20\n", "down"),
                                    ("up 15.49\n", "down"), ("up 21.00\n", "down"),
                                    ("up invalid\n", "down"), ("up 20.20\n", "up")]:
                with self.subTest(value=value):
                    if value is not None:
                        sample.write_text(value)
                    subprocess.run(["lua", script, expected], check=True)

    def test_only_reserved_doh_health_requests_use_the_gate(self):
        template = self.templates.get_template("backend-haproxy.cfg.j2")
        enabled = template.render(**self.config)
        disabled = template.render(**{**self.config, "desk_wifi_uplink_gateway": ""})
        added = set(enabled.splitlines()) - set(disabled.splitlines())
        self.assertEqual({line for line in added if "http-request" in line}, {
            "    http-request deny deny_status 503 if dns_query dns_health_question !{ lua.desk_uplink_up -m bool }",
            "    http-request return status 204 if uplink_sample METH_GET { lua.desk_uplink_up -m bool }",
            "    http-request return status 503 if uplink_sample METH_GET",
        })
        self.assertLess(enabled.index("http-request deny unless { src"), enabled.index("acl uplink_sample"))


if __name__ == "__main__":
    unittest.main()
