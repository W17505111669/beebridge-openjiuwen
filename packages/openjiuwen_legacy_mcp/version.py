"""Version from source metadata or the installed distribution."""
from importlib.metadata import version
from pathlib import Path
import tomllib

_source = Path(__file__).resolve().parents[2] / "pyproject.toml"
VERSION = (tomllib.loads(_source.read_text("utf-8"))["project"]["version"]
           if _source.is_file() else version("beebridge-openjiuwen"))
RELEASE = ".".join(VERSION.split(".")[:2])
