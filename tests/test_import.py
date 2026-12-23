from importlib.metadata import version

from lol_game_data_snapshot import __version__


def test_import_version() -> None:
    assert __version__ == version("lol-game-data-snapshot")
