import unittest

from macmonitor.battery import parse_ioreg_battery, parse_pmset_battery
from macmonitor.collector import TelemetryCollector
from macmonitor.gpu import parse_ioaccelerator_stats, parse_powermetrics_gpu_mw
from macmonitor.network import parse_default_route_interface, parse_netstat_ibn
from macmonitor.processes import parse_ps_output
from macmonitor.temperature import parse_pmset_therm
from macmonitor.vpn import detect_wireguard_processes, parse_scutil_nc, parse_utun_interfaces


class TestCollectors(unittest.TestCase):
    def test_live_collector_snapshot_schema(self) -> None:
        collector = TelemetryCollector()
        snap = collector.collect_all(include_processes=True)
        for key in ("cpu", "ram", "battery", "storage", "network", "temperature", "gpu", "vpn", "system", "processes"):
            self.assertIn(key, snap)
        self.assertIsInstance(snap["cpu"]["cores"], int)
        self.assertGreater(snap["ram"]["total_gb"], 0)
        self.assertGreater(snap["storage"]["total_gb"], 0)
        self.assertLessEqual(len(snap["processes"]), 5)

    def test_battery_parsers(self) -> None:
        ioreg_sample = (
            '+-o AppleSmartBattery  <class AppleSmartBattery>\n'
            '  "CurrentCapacity" = 87\n'
            '  "MaxCapacity" = 100\n'
            '  "IsCharging" = Yes\n'
            '  "ExternalConnected" = Yes\n'
            '  "TimeRemaining" = 42\n'
        )
        b = parse_ioreg_battery(ioreg_sample)
        self.assertIsNotNone(b)
        assert b is not None
        self.assertEqual(b["percentage"], 87)
        self.assertTrue(b["charging"])
        self.assertEqual(b["time_remaining_min"], 42)
        self.assertIsNone(parse_ioreg_battery(""))

        pm = parse_pmset_battery(
            "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t74%; discharging; 3:15 remaining present: true"
        )
        self.assertIsNotNone(pm)
        assert pm is not None
        self.assertEqual(pm["percentage"], 74)
        self.assertFalse(pm["charging"])
        self.assertFalse(pm["ac_connected"])
        self.assertEqual(pm["time_remaining_min"], 195)

    def test_network_parsers(self) -> None:
        self.assertEqual(parse_default_route_interface("   interface: en0\n"), "en0")
        netstat_sample = (
            "Name  Mtu   Network       Address            Ipkts Ierrs     Ibytes    Opkts Oerrs     Obytes  Coll\n"
            "en0   1500  <Link#14>     34:66:91:e9:af:68   1000     0    1234567      900     0     654321     0\n"
            "lo0   16384 <Link#1>                            50     0       5000       50     0       5000     0\n"
        )
        parsed = parse_netstat_ibn(netstat_sample)
        self.assertEqual(parsed["en0"], (1234567, 654321))

    def test_vpn_parsers(self) -> None:
        sc = '* (Connected)   12345678-1234-1234-1234-1234567890AB PPPoE/IKEv2 "AnbuVPN"\n* (Disconnected) ABCD-1234 IPSec "Work"\n'
        self.assertEqual(parse_scutil_nc(sc), ["AnbuVPN"])

        ifc = (
            "utun0: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380\n"
            "\tinet6 fe80::1%utun0 prefixlen 64 scopeid 0x10\n"
            "utun3: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1420\n"
            "\tinet 10.8.0.2 --> 10.8.0.1 netmask 0xffffffff\n"
        )
        utuns = parse_utun_interfaces(ifc)
        self.assertEqual(len(utuns), 1)
        self.assertEqual(utuns[0]["interface"], "utun3")
        self.assertTrue(detect_wireguard_processes("launchd\nwireguard-go\n"))

    def test_gpu_and_thermal_parsers(self) -> None:
        io_acc = '  | "PerformanceStatistics" = {"Device Utilization %"=42,"Renderer Utilization %"=40,"Tiler Utilization %"=17,"In use system memory"=532676608}\n'
        g = parse_ioaccelerator_stats(io_acc)
        self.assertEqual(g["usage"], 42.0)
        self.assertEqual(g["renderer_pct"], 40.0)
        self.assertEqual(parse_powermetrics_gpu_mw("GPU Power: 412.5 mW"), 412.5)
        self.assertEqual(parse_pmset_therm("CPU_Speed_Limit = 75"), ("serious", True))
        self.assertEqual(parse_pmset_therm("Note: No thermal warning level has been recorded"), ("nominal", False))

    def test_process_sanitization(self) -> None:
        ps_sample = (
            " %CPU   RSS COMM\n"
            " 45.2 204800 /Applications/TestApp.app/Contents/MacOS/TestApp\n"
            " 10.0  10240 python3\n"
        )
        procs = parse_ps_output(ps_sample, limit=5)
        self.assertEqual(len(procs), 2)
        self.assertEqual(procs[0]["name"], "TestApp")
        self.assertEqual(procs[0]["mem_mb"], 200.0)


if __name__ == "__main__":
    unittest.main()
