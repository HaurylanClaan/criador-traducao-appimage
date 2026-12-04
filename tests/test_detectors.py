import tempfile
import unittest
from pathlib import Path

from detectors import detect_games


class DetectSteamGamesTests(unittest.TestCase):
    def test_discovers_installed_game_in_additional_library_without_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            home = Path(temporary_directory) / "home"
            steam_root = home / ".steam" / "steam"
            extra_library = Path(temporary_directory) / "SteamLibrary"
            game_dir = extra_library / "steamapps" / "common" / "Example Game"
            game_dir.mkdir(parents=True)
            (extra_library / "steamapps" / "common" / "Proton Experimental").mkdir()
            (steam_root / "steamapps").mkdir(parents=True)
            (steam_root / "steamapps" / "libraryfolders.vdf").write_text(
                f'"libraryfolders" {{ "1" {{ "path" "{extra_library}" }} }}',
                encoding="utf-8",
            )
            (extra_library / "steamapps" / "appmanifest_12345.acf").write_text(
                '"AppState" { "appid" "12345" "name" "Example Game" '
                '"installdir" "Example Game" }',
                encoding="utf-8",
            )
            (extra_library / "steamapps" / "appmanifest_1493710.acf").write_text(
                '"AppState" { "appid" "1493710" "name" "Proton Experimental" '
                '"installdir" "Proton Experimental" }',
                encoding="utf-8",
            )
            (extra_library / "steamapps" / "common" / "SteamLinuxRuntime_4").mkdir()
            (extra_library / "steamapps" / "appmanifest_4183110.acf").write_text(
                '"AppState" { "appid" "4183110" "name" "Steam Linux Runtime 4.0" '
                '"installdir" "SteamLinuxRuntime_4" }',
                encoding="utf-8",
            )
            (extra_library / "steamapps" / "common" / "Steamworks Shared").mkdir()
            (extra_library / "steamapps" / "appmanifest_228980.acf").write_text(
                '"AppState" { "appid" "228980" "name" "Steamworks Common Redistributables" '
                '"installdir" "Steamworks Shared" }',
                encoding="utf-8",
            )

            games = detect_games(home)

            self.assertEqual(len(games), 1)
            self.assertEqual(games[0].name, "Example Game")
            self.assertEqual(games[0].app_id, "12345")
            self.assertEqual(games[0].game_dir, game_dir)
            self.assertEqual(games[0].prefix, extra_library / "steamapps" / "compatdata" / "12345" / "pfx")
            self.assertFalse(games[0].prefix.exists())

    def test_returns_empty_when_no_steam_library_exists(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            self.assertEqual(detect_games(Path(temporary_directory)), [])


if __name__ == "__main__":
    unittest.main()
