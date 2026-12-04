import tempfile
import unittest
from pathlib import Path

from detectors import GameInstall
from sandbox import WinePrefixSandbox


class WinePrefixSandboxTests(unittest.TestCase):
    def test_collects_only_translation_files_from_overlay_upper_layer(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            game_dir = root / "game"
            game_dir.mkdir()
            (game_dir / "existing.dat").write_text("original", encoding="utf-8")
            compatdata = root / "compatdata" / "12345"
            game = GameInstall(
                name="Example Game",
                prefix=compatdata / "pfx",
                source="Steam",
                app_id="12345",
                game_dir=game_dir,
                compatdata=compatdata,
            )

            with WinePrefixSandbox(game) as sandbox:
                updated = sandbox.upper_game / "existing.dat"
                updated.write_text("translated", encoding="utf-8")
                added = sandbox.upper_game / "localization" / "strings.dat"
                added.parent.mkdir()
                added.write_text("translation", encoding="utf-8")
                (sandbox.upper_game / "setup.exe").write_text("installer", encoding="utf-8")
                (sandbox.upper_game / "install.log").write_text("metadata", encoding="utf-8")

                changes = sandbox.changes()

                self.assertEqual(
                    [(change.relative_path, change.change) for change in changes],
                    [
                        ("existing.dat", "modified"),
                        ("localization/strings.dat", "added"),
                    ],
                )
                self.assertEqual(sandbox.payload_path(changes[0]).read_text(encoding="utf-8"), "translated")
                self.assertEqual((game_dir / "existing.dat").read_text(encoding="utf-8"), "original")

    def test_runs_installer_in_overlay_without_creating_a_real_proton_prefix(self) -> None:
        with tempfile.TemporaryDirectory(dir="/var/tmp") as temporary_directory:
            root = Path(temporary_directory)
            game_dir = root / "game"
            game_dir.mkdir()
            compatdata = root / "compatdata" / "12345"
            installer = root / "translation.exe"
            proton_directory = root / "proton"
            proton_directory.mkdir()
            installer.write_text(
                f"#!/bin/sh\nprintf translated > '{game_dir / 'translation.dat'}'\n",
                encoding="utf-8",
            )
            installer.chmod(0o755)
            proton_runner = proton_directory / "fake-proton"
            private_tmp_probe = Path("/tmp") / f"wine-server-check-{root.name}"
            x11_socket_directory = Path("/tmp/.X11-unix")
            x11_socket = next(
                (path for path in x11_socket_directory.glob("*") if path.is_socket()),
                None,
            )
            x11_socket_check = (
                f'test -S "/tmp/.X11-unix/{x11_socket.name}" || exit 6\n'
                if x11_socket is not None
                else ""
            )
            steamclient_library = Path.home() / ".steam" / "sdk64" / "steamclient.so"
            steamclient_check = (
                'test -r "$HOME/.steam/sdk64/steamclient.so" || exit 7\n'
                if steamclient_library.is_file()
                else ""
            )
            proton_runner.write_text(
                "#!/bin/sh\n"
                'lock="$(dirname "$0")/dist.lock"\n'
                'touch "$lock" || exit 4\n'
                f'touch "{private_tmp_probe}" || exit 5\n'
                f"{x11_socket_check}"
                f"{steamclient_check}"
                'test "$1" = run || exit 2\n'
                "shift\n"
                'exec "$@"\n',
                encoding="utf-8",
            )
            proton_runner.chmod(0o755)
            game = GameInstall(
                name="Example Game",
                prefix=compatdata / "pfx",
                source="Steam",
                app_id="12345",
                game_dir=game_dir,
                compatdata=compatdata,
                proton_runner=proton_runner,
            )

            with WinePrefixSandbox(game) as sandbox:
                self.assertEqual(sandbox.run(installer), 0)
                self.assertEqual(
                    [(change.relative_path, change.change) for change in sandbox.changes()],
                    [("translation.dat", "added")],
                )
                self.assertFalse((game_dir / "translation.dat").exists())
            self.assertFalse((proton_directory / "dist.lock").exists())
            self.assertFalse(private_tmp_probe.exists())


if __name__ == "__main__":
    unittest.main()
