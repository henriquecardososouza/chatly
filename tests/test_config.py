import argparse
import os
from pathlib import Path

import pytest

from common.config import Config, add_common_args, config_from_args, load_config, load_env_file


def parse(*argv: str) -> Config:
    parser = argparse.ArgumentParser()
    add_common_args(parser)
    return config_from_args(parser.parse_args(argv))


def test_project_config_loads_with_expected_defaults():
    cfg = parse()
    assert cfg.server.port == 5050
    assert cfg.tls.enabled is True
    assert cfg.bot.name == "bot"
    assert "português do Brasil" in cfg.bot.system_prompt


def test_tls_paths_are_resolved_against_the_config_directory(tmp_path):
    config = tmp_path / "sub" / "config.toml"
    config.parent.mkdir()
    config.write_text('[tls]\nca = "certs/ca.pem"\ncert = "/abs/server.pem"\n', encoding="utf-8")
    cfg = load_config(config)
    assert Path(cfg.tls.ca) == config.parent / "certs" / "ca.pem"
    assert Path(cfg.tls.cert) == Path("/abs/server.pem").resolve() or cfg.tls.cert == "/abs/server.pem"


def test_cli_overrides_win_over_the_file():
    cfg = parse("--host", "0.0.0.0", "--port", "6000", "--no-tls")
    assert (cfg.server.host, cfg.server.port, cfg.tls.enabled) == ("0.0.0.0", 6000, False)


def test_env_file_is_parsed_and_never_overrides_real_variables(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        "# comentário\n\nPLAIN=um\nexport EXPORTED=dois\nQUOTED=\"com aspas\"\nSINGLE='simples'\n"
        "EMPTY=\nALREADY=do-arquivo\nno_equals_sign\n",
        encoding="utf-8",
    )
    for name in ("PLAIN", "EXPORTED", "QUOTED", "SINGLE", "EMPTY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ALREADY", "do-ambiente")
    load_env_file(env)
    assert os.environ["PLAIN"] == "um"
    assert os.environ["EXPORTED"] == "dois"
    assert os.environ["QUOTED"] == "com aspas"
    assert os.environ["SINGLE"] == "simples"
    assert "EMPTY" not in os.environ
    assert os.environ["ALREADY"] == "do-ambiente"
    for name in ("PLAIN", "EXPORTED", "QUOTED", "SINGLE"):
        monkeypatch.delenv(name)


def test_missing_env_file_is_fine(tmp_path):
    load_env_file(tmp_path / "nao-existe.env")


def test_unknown_options_are_rejected(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("[server]\nprot = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="prot"):
        load_config(config)


def test_the_storage_path_is_resolved_against_the_config_folder(tmp_path):
    (tmp_path / "c.toml").write_text('[storage]\npath = "dados/fila.db"\n', encoding="utf-8")
    cfg = load_config(tmp_path / "c.toml")
    assert cfg.storage.path == str(tmp_path / "dados" / "fila.db")
    assert cfg.source == str((tmp_path / "c.toml").resolve())


def test_an_absolute_storage_path_is_kept(tmp_path):
    target = tmp_path / "abs" / "fila.db"
    (tmp_path / "c.toml").write_text(f"[storage]\npath = '{target.as_posix()}'\n", encoding="utf-8")
    assert Path(load_config(tmp_path / "c.toml").storage.path) == target


def test_the_shipped_config_stores_the_session_database_in_data():
    cfg = load_config()
    assert Path(cfg.storage.path).name == "chatly.db" and Path(cfg.storage.path).parent.name == "data"


def test_an_unknown_storage_option_is_refused(tmp_path):
    (tmp_path / "c.toml").write_text("[storage]\nsurpresa = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="surpresa"):
        load_config(tmp_path / "c.toml")
