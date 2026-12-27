"""Unit tests for mproton_library (no Steam, network or Wine needed).

Run: python3 -m unittest discover -s library/tests
"""
import hashlib
import importlib
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.steam = t / "Steam"
        self.macos = self.steam / "Steam.AppBundle/Steam/Contents/MacOS"
        self.macos.mkdir(parents=True)
        os.environ.update(MPROTON_STEAM_ROOT=str(self.steam), MPROTON_LIBRARY_HOME=str(t / "state"),
                          MPROTON_PREFIXES=str(t / "prefixes"), MPROTON_REPORTS=str(t / "reports"))
        sys.path.insert(0, str(HERE.parent))
        import mproton_library
        self.m = importlib.reload(mproton_library)
        self.m.steam_status = lambda: {"running": False, "pid": None, "started": None}
        self.m.steamcmd_info = lambda appid, refresh=False, offline=False: self.infos.get(str(appid))
        self.infos = {}

    def tearDown(self):
        self.tmp.cleanup()
        sys.path.remove(str(HERE.parent))


class DevCfg(Base):
    def cfg(self):
        return self.m.DEV_CFG

    def test_absent_roundtrip_deletes_file(self):
        st = self.m.set_dev_cfg(True)
        self.assertTrue(st["enabled"])
        self.assertEqual(self.cfg().read_text(), "@sSteamCmdForcePlatformType windows\n")
        st = self.m.set_dev_cfg(False)
        self.assertFalse(st["enabled"])
        self.assertFalse(self.cfg().exists())

    def test_existing_file_kept_byte_identical(self):
        orig = "foo 1\n@sSteamCmdForcePlatformType macos\nbar 2\n"
        self.cfg().write_text(orig)
        self.m.set_dev_cfg(True)
        self.assertEqual(self.cfg().read_text(), "foo 1\n@sSteamCmdForcePlatformType windows\nbar 2\n")
        self.m.set_dev_cfg(False)
        self.assertEqual(self.cfg().read_text(), orig)

    def test_existing_file_without_line(self):
        self.cfg().write_text("foo 1\n")
        self.m.set_dev_cfg(True)
        self.assertEqual(self.cfg().read_text(), "foo 1\n@sSteamCmdForcePlatformType windows\n")
        self.m.set_dev_cfg(False)
        self.assertEqual(self.cfg().read_text(), "foo 1\n")

    def test_on_twice_is_one_line(self):
        self.m.set_dev_cfg(True)
        self.m.set_dev_cfg(True)
        self.assertEqual(self.cfg().read_text().count("SteamCmdForcePlatformType"), 1)

    def test_backups_written(self):
        self.cfg().write_text("x\n")
        self.m.set_dev_cfg(True)
        backups = list((self.m.STATE_DIR / "steam_dev.cfg.backups").iterdir())
        self.assertEqual([b.read_text() for b in backups], ["x\n"])


class Discovery(Base):
    def test_depot_and_library(self):
        depot = self.macos / "steamapps/content/app_100/depot_101"
        (depot / "Bin").mkdir(parents=True)
        (depot / "Bin/Game.exe").write_text("MZ")
        (depot / "UnityCrashHandler64.exe").write_text("MZ")
        self.infos["100"] = {"common": {"name": "Depot Game"}, "config": {"launch": {
            "0": {"executable": "bin\\game.exe", "arguments": "-x", "config": {"oslist": "windows"}},
            "1": {"executable": "Game.app", "config": {"oslist": "macos"}}}}}
        # library: one Windows install, one Mac install
        lib = self.steam / "steamapps"
        (lib / "common/Win/").mkdir(parents=True)
        (lib / "common/Win/win.exe").write_text("MZ")
        (lib / "common/Mac/Mac.app").mkdir(parents=True)
        (lib / "appmanifest_200.acf").write_text('"AppState"\n{\n\t"appid"\t\t"200"\n\t"name"\t\t"Win Game"\n\t"installdir"\t\t"Win"\n}\n')
        (lib / "appmanifest_300.acf").write_text('"AppState"\n{\n\t"appid"\t\t"300"\n\t"name"\t\t"Mac Game"\n\t"installdir"\t\t"Mac"\n}\n')
        (lib / "libraryfolders.vdf").write_text('"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"%s"\n\t}\n}\n' % self.steam)
        games = {g["appid"]: g for g in self.m.scan_games()}
        self.assertEqual(sorted(games), ["100", "200"])
        g = games["100"]
        self.assertEqual(g["name"], "Depot Game")
        self.assertEqual(g["launch"]["source"], "steam")
        self.assertTrue(g["launch"]["exe"].endswith("Bin/Game.exe"))
        self.assertEqual(g["launch"]["args"], "-x")
        self.assertEqual(games["200"]["launch"]["source"], "guess")  # no launch info offline
        self.assertFalse(games["200"]["verified_windows"])

    def test_vanished_file_degrades_one_game(self):
        for appid in ("100", "400"):
            depot = self.macos / f"steamapps/content/app_{appid}/depot_{appid}1"
            depot.mkdir(parents=True)
            (depot / "game.exe").write_text("MZ")
        real = self.m.resolve_launch

        def flaky(appid, dirs, gs, info):
            if appid == "100":  # Steam deleted a file between listing and stat
                raise FileNotFoundError(2, "No such file or directory", str(dirs[0]))
            return real(appid, dirs, gs, info)

        self.m.resolve_launch = flaky
        games = {g["appid"]: g for g in self.m.scan_games()}
        self.assertEqual(sorted(games), ["100", "400"])
        self.assertTrue(games["400"]["launch"]["ok"])
        self.assertFalse(games["100"]["launch"]["ok"])
        self.assertIn("changed during scan", games["100"]["launch"]["note"])
        self.assertEqual(set(games["100"]), set(games["400"]))  # same shape

    def test_steam_info_error_skips_only_that_info(self):
        for appid in ("100", "400"):
            depot = self.macos / f"steamapps/content/app_{appid}/depot_{appid}1"
            depot.mkdir(parents=True)
            (depot / "game.exe").write_text("MZ")

        def info(appid, refresh=False, offline=False):
            if appid == "100":
                raise FileNotFoundError(2, "No such file or directory")
            return None

        self.m.steamcmd_info = info
        self.assertEqual(sorted(g["appid"] for g in self.m.scan_games()), ["100", "400"])

    def test_concurrent_atomic_writes(self):
        # Two servers caching the same steamcmd reply used to share one .tmp file.
        import threading
        path = self.m.STATE_DIR / "x.json"
        errors = []

        def w(i):
            try:
                for _ in range(50):
                    self.m.write_json_atomic(path, {"i": i})
            except OSError as e:
                errors.append(e)

        ts = [threading.Thread(target=w, args=(i,)) for i in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors, [])
        self.assertIn(json.loads(path.read_text())["i"], range(4))
        self.assertEqual([p.name for p in path.parent.iterdir()], ["x.json"])

    def test_override(self):
        depot = self.macos / "steamapps/content/app_100/depot_101"
        depot.mkdir(parents=True)
        (depot / "a.exe").write_text("MZ")
        (depot / "b.exe").write_text("MZ")
        s = self.m.load_settings()
        s["games"]["100"] = {"exe": "b.exe"}
        self.m.save_settings(s)
        g = self.m.find_game("100")
        self.assertEqual(g["launch"]["source"], "override")
        self.assertTrue(g["launch"]["exe"].endswith("b.exe"))


class Env(Base):
    def test_build_env(self):
        os.environ["PROTON_USE_WINED3D"] = "1"  # inherited, must not leak
        try:
            gs = {"backend": "dxmt", "winedebug": "+steamclient", "env": "FOO=bar\n# c\nexport X='y z'"}
            paths = {"proton_ref": "/ref", "wine_dir": "/wine"}
            env = self.m.build_env("42", gs, paths)
        finally:
            del os.environ["PROTON_USE_WINED3D"]
        self.assertEqual(env["PROTON_USE_DXMT"], "1")
        self.assertNotIn("PROTON_USE_WINED3D", env)
        self.assertEqual((env["FOO"], env["X"], env["WINEDEBUG"]), ("bar", "y z", "+steamclient"))
        self.assertEqual((env["SteamAppId"], env["SteamGameId"], env["PROTON_LOG"]), ("42", "42", "1"))
        self.assertTrue(env["STEAM_COMPAT_DATA_PATH"].endswith("prefixes/42"))

    def test_env_errors(self):
        _, errs = self.m.parse_env_lines("1BAD=x\nnoequals")
        self.assertEqual(len(errs), 2)

    def test_vdf(self):
        d = self.m.parse_vdf('"a"\n{\n // c\n "b" "x \\"q\\""\n "c" { "d" "1" }\n}')
        self.assertEqual(d, {"a": {"b": 'x "q"', "c": {"d": "1"}}})


class ReleaseLayout(Base):
    def test_wine_beside_app(self):
        t = Path(self.tmp.name)
        (t / "dl/wine/bin").mkdir(parents=True)
        (t / "dl/wine/bin/wine").touch()
        s = {"paths": {}, "games": {}, "dev_cfg": {}}
        os.environ["MPROTON_APP_PATH"] = str(t / "dl/mproton Library.app")
        try:
            os.environ.pop("MPROTON_WINE_DIR", None)
            self.assertEqual(self.m.resolve_paths(s)["wine_dir"], str(t / "dl/wine"))
            s["paths"]["wine_dir"] = "/nowhere"  # unusable setting: falls through
            self.assertEqual(self.m.resolve_paths(s)["wine_dir"], str(t / "dl/wine"))
        finally:
            del os.environ["MPROTON_APP_PATH"]

    def test_version_without_git(self):
        t = Path(self.tmp.name) / "app/mproton"
        (t / "library").mkdir(parents=True)
        (t / "VERSION").write_text("0.3.0 (abc1234)\n")
        self.m.REPO = t
        calls = []
        self.m.run_cmd = lambda cmd, timeout=20: calls.append(cmd) or (0, "")
        self.assertEqual(self.m.repo_version(), "0.3.0 (abc1234)")
        self.assertEqual(self.m.repo_version(), "0.3.0 (abc1234)")
        self.assertEqual(calls, [])  # never runs git (a stub without the Command Line Tools)


class Depots(Base):
    # Shape of api.steamcmd.net data for Hypernet Explorer (4193010), 2026-11-20.
    HYPERNET = {"common": {"name": "Hypernet Explorer", "type": "Game", "oslist": "windows"},
                "depots": {"228989": {"config": {"oslist": "windows"}, "depotfromapp": "228980",
                                      "sharedinstall": "1"},
                           "4193011": {"config": {"osarch": "64", "oslist": "windows"},
                                       "manifests": {"public": {"gid": "1", "size": "500000000"},
                                                     "beta": {"gid": "2"}}},
                           "baselanguages": "english", "branches": {"public": {}}}}

    def test_hypernet(self):
        self.infos["4193010"] = self.HYPERNET
        d = self.m.depot_lookup("4193010")
        self.assertEqual(d["commands"], ["download_depot 4193010 4193011"])
        self.assertEqual((d["name"], d["mac"]), ("Hypernet Explorer", False))
        skipped = [e for e in d["depots"] if not e["needed"]]
        self.assertEqual([e["depot"] for e in skipped], ["228989"])
        self.assertIn("redistributable", skipped[0]["why"])
        self.assertEqual(d["depots"][0]["size"], 500000000)
        self.assertFalse(d["depots"][0]["downloaded"])
        (self.m.CONTENT_DIR / "app_4193010/depot_4193011").mkdir(parents=True)
        self.assertTrue(self.m.depot_lookup("4193010")["depots"][0]["downloaded"])

    def test_mixed(self):
        pub = {"manifests": {"public": {"gid": "1", "size": "10"}}}
        info = {"depots": {
            "11": dict(pub, config={"oslist": "macos"}),                       # Mac only: hidden
            "12": dict(pub, config={"oslist": "windows", "osarch": "64"}),     # needed
            "13": dict(pub, config={"oslist": "windows", "osarch": "32"}),     # 32-bit twin
            "14": dict(pub),                                                   # all platforms
            "15": dict(pub, config={"language": "german"}),                    # other language
            "16": dict(pub, config={"language": "english"}),                   # needed
            "17": dict(pub, dlcappid="99"),                                    # DLC
            "18": {"config": {"oslist": "windows"}, "manifests": {"beta": {"gid": "3"}}},  # no public
            "19": dict(pub, config={"lowviolence": "1"}),
        }}
        deps = {e["depot"]: e for e in self.m.windows_depots(info)}
        self.assertNotIn("11", deps)
        self.assertEqual(sorted(k for k, e in deps.items() if e["needed"]), ["12", "14", "16"])
        self.assertIn("32-bit", deps["13"]["why"])
        self.assertIn("german", deps["15"]["why"])
        self.assertIn("DLC", deps["17"]["why"])
        self.assertIn("public", deps["18"]["why"])
        self.assertIn("low-violence", deps["19"]["why"])

    def test_only_32bit_is_needed(self):
        info = {"depots": {"5": {"config": {"oslist": "windows", "osarch": "32"},
                                 "manifests": {"public": {"gid": "1"}}}}}
        self.assertTrue(self.m.windows_depots(info)[0]["needed"])

    def test_search_by_appid_and_name(self):
        self.infos["4193010"] = self.HYPERNET
        r = self.m.store_search(" 4193010 ")
        self.assertEqual((r[0]["appid"], r[0]["windows"], r[0]["mac"]), ("4193010", True, False))
        self.assertEqual(self.m.store_search("123"), [])
        self.assertEqual(self.m.store_search("  "), [])
        seen = []
        self.m._fetch_json = lambda url: seen.append(url) or {"items": [
            {"type": "app", "id": 4193010, "name": "Hypernet Explorer",
             "platforms": {"windows": True, "mac": False, "linux": False}},
            {"type": "sub", "id": 5, "name": "a package"}]}
        r = self.m.store_search("hypernet explorer")
        self.assertEqual([x["appid"] for x in r], ["4193010"])
        self.assertIn("term=hypernet+explorer", seen[0])

    def test_lookup_offline(self):
        with self.assertRaises(RuntimeError):
            self.m.depot_lookup("1")


class Updates(Base):
    DONE = ('[%s] Depot download complete : "/x/MacOS\\steamapps\\content\\app_%s\\depot_%s" '
            '(manifest %s) \n')

    def setUp(self):
        super().setUp()
        self.depot("100", "101")
        (self.steam / "logs").mkdir()
        (self.steam / "depotcache").mkdir()

    def depot(self, app, depot):
        d = self.macos / f"steamapps/content/app_{app}/depot_{depot}"
        d.mkdir(parents=True)
        (d / "game.exe").write_text("MZ")

    def log(self, *lines, name="console_log.txt"):
        (self.steam / "logs" / name).write_text("noise\n" + "".join(self.DONE % x for x in lines))

    def info(self, fetched=None, app="100", **gids):
        depots = {k[1:]: {"manifests": {"public": {"gid": v, "download": "1000"}}}
                  for k, v in gids.items()}
        self.m.write_json_atomic(self.m.CACHE_DIR / f"{app}.json",
                                 {"fetched": fetched or self.m.now_iso(), "data": {"depots": depots}})

    def update(self):
        return self.m.find_game("100")["update"]

    def test_available_then_updated(self):
        self.log(("2026-01-01 10:00:00", "100", "101", "11"))
        self.info(d101="22")
        u = self.update()
        self.assertEqual((u["state"], u["stale"]), ("available", False))
        self.assertEqual(u["commands"], ["download_depot 100 101"])
        self.assertEqual((u["depots"][0]["installed"], u["depots"][0]["public"],
                          u["depots"][0]["download"]), ("11", "22", 1000))
        self.log(("2026-01-01 10:00:00", "100", "101", "11"), ("2026-01-02 10:00:00", "100", "101", "22"))
        self.assertEqual(self.update()["state"], "current")

    def test_started_download_does_not_count(self):
        # Steam writes the new manifest to depotcache before the files are there.
        self.log(("2026-01-01 10:00:00", "100", "101", "11"))
        (self.steam / "depotcache/101_22.manifest").touch()
        self.info(d101="22")
        self.assertEqual(self.update()["state"], "available")

    def test_remembered_after_log_rotation(self):
        self.log(("2026-01-01 10:00:00", "100", "101", "11"))
        self.update()
        self.log()
        self.info(d101="22")
        self.assertEqual(self.update()["depots"][0]["installed"], "11")

    def test_newest_log_wins(self):
        self.log(("2026-01-01 10:00:00", "100", "101", "11"), name="console_log.previous.txt")
        self.log(("2026-01-02 10:00:00", "100", "101", "22"))
        self.info(d101="22")
        self.assertEqual(self.update()["state"], "current")

    def test_depotcache_fallback(self):
        for gid, t in (("11", 1000), ("22", 2000)):
            p = self.steam / f"depotcache/101_{gid}.manifest"
            p.touch()
            os.utime(p, (t, t))
        self.info(d101="22")
        self.assertEqual(self.update()["state"], "current")

    def test_info_older_than_download_is_not_an_update(self):
        self.log(("2026-01-02 10:00:00", "100", "101", "22"))
        self.info(fetched="2026-01-01T10:00:00", d101="11")
        u = self.update()
        self.assertEqual((u["state"], u["stale"], u["commands"]), ("unknown", True, []))

    def test_only_outdated_depots_listed(self):
        self.depot("100", "102")
        self.log(("2026-01-01 10:00:00", "100", "101", "11"), ("2026-01-01 10:00:00", "100", "102", "5"))
        self.info(d101="22", d102="5")
        self.assertEqual(self.update()["commands"], ["download_depot 100 101"])

    def test_unknown_without_info_or_build(self):
        self.assertEqual((self.update()["state"], self.update()["stale"]), ("unknown", True))
        self.info(d101="22")  # nothing says which build is on disk
        self.assertEqual((self.update()["state"], self.update()["stale"]), ("unknown", False))

    def test_check_fetches_only_stale(self):
        self.depot("400", "401")
        self.info(d101="22")
        self.info(app="400", fetched="2026-01-01T10:00:00", d401="1")
        asked = []

        def info(appid, refresh=False, offline=False):
            if refresh:
                asked.append(appid)
            return None

        self.m.steamcmd_info = info
        self.assertEqual(self.m.check_updates(), {"checked": 0, "failed": 1})
        self.assertEqual(asked, ["400"])


class Leftovers(Base):
    NEW = b"new build" * 100

    @staticmethod
    def field(num, v):
        def varint(n):
            out = b""
            while n > 127:
                out, n = out + bytes([n & 127 | 128]), n >> 7
            return out + bytes([n])
        if isinstance(v, int):
            return varint(num << 3) + varint(v)
        return varint(num << 3 | 2) + varint(len(v)) + v

    def setUp(self):
        super().setUp()
        self.dir = self.macos / "steamapps/content/app_100/depot_101"
        (self.dir / "Paks").mkdir(parents=True)
        (self.dir / "game.exe").write_bytes(b"MZ")
        self.pak = self.dir / "Paks/a.pak"
        for d in ("logs", "depotcache"):
            (self.steam / d).mkdir()
        self.finish("11")

    def finish(self, gid):
        (self.steam / "logs/console_log.txt").write_text(Updates.DONE % (
            self.m.now_iso().replace("T", " "), "100", "101", gid))

    def manifest(self, gid="11", name=b"Paks\\a.pak", data=None):
        data = self.NEW if data is None else data
        f = self.field
        folder = f(1, f(1, b"Paks") + f(2, 0) + f(3, 64))
        entry = f(1, f(1, name) + f(2, len(data)) + f(3, 0) + f(5, hashlib.sha1(data).digest())
                  + f(6, f(1, b"chunk") + b"\x15abcd"))
        (self.steam / f"depotcache/101_{gid}.manifest").write_bytes(
            struct.pack("<II", 0x71F617D0, len(folder + entry)) + folder + entry + b"rest")

    def trim(self):
        return self.m.trim_leftovers(self.m.find_game("100"))

    def test_leftover_is_cut_once(self):
        self.manifest()
        self.pak.write_bytes(self.NEW + b"old index")
        self.assertEqual(self.trim(), [{"file": "Paks/a.pak", "bytes": 9}])
        self.assertEqual(self.pak.read_bytes(), self.NEW)
        self.m.manifest_files = None  # the same download isn't checked again
        self.assertEqual(self.trim(), [])

    def test_modified_file_is_kept(self):
        self.manifest()
        self.pak.write_bytes(b"MOD" + self.NEW)
        self.assertEqual(self.trim(), [])
        self.assertEqual(self.pak.read_bytes(), b"MOD" + self.NEW)

    def test_file_written_after_download_is_kept(self):
        self.manifest()
        self.pak.write_bytes(self.NEW + b"appended by the game")
        later = self.pak.stat().st_mtime + 60
        os.utime(self.pak, (later, later))
        self.assertEqual(self.trim(), [])
        self.assertEqual(self.pak.stat().st_size, len(self.NEW) + 20)

    def test_path_outside_depot_is_kept(self):
        self.manifest(name=b"..\\out.bin")
        out = self.dir.parent / "out.bin"
        out.write_bytes(self.NEW + b"x")
        self.assertEqual(self.trim(), [])
        self.assertEqual(out.stat().st_size, len(self.NEW) + 1)

    def test_bad_or_missing_manifest_is_retried(self):
        self.pak.write_bytes(self.NEW + b"old")
        self.assertEqual(self.trim(), [])  # missing
        (self.steam / "depotcache/101_11.manifest").write_bytes(b"garbage")
        self.assertEqual(self.trim(), [])
        self.manifest()
        self.assertEqual(len(self.trim()), 1)

    def test_next_update_is_checked(self):
        self.manifest()
        self.pak.write_bytes(self.NEW)
        self.assertEqual(self.trim(), [])
        self.manifest("22", data=b"v3")
        self.pak.write_bytes(b"v3" + self.NEW)
        self.finish("22")
        self.assertEqual(len(self.trim()), 1)
        self.assertEqual(self.pak.read_bytes(), b"v3")


if __name__ == "__main__":
    unittest.main()
