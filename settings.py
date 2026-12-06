"""Load/save DualAudio settings as JSON in %APPDATA%\\DualAudio."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

log = logging.getLogger("dualaudio.settings")

APP_NAME = "DualAudio"


def app_dir() -> Path:
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    path = Path(base) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def settings_path() -> Path:
    return app_dir() / "settings.json"


@dataclass
class TargetSettings:
    enabled: bool = False
    delay_ms: int = 0
    volume: int = 100          # percent


@dataclass
class Settings:
    source: str | None = None                       # device name; None = Windows default
    targets: dict[str, TargetSettings] = field(default_factory=dict)
    autostart: bool = False
    geometry: str | None = None
    buffer_ms: int = 60                             # safety buffer shared by all targets
    auto_buffer: bool = True

    def target(self, name: str) -> TargetSettings:
        if name not in self.targets:
            self.targets[name] = TargetSettings()
        return self.targets[name]


def load() -> Settings:
    path = settings_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings()
    except Exception as exc:
        log.warning("could not read %s: %s", path, exc)
        return Settings()
    s = Settings(
        source=raw.get("source") or None,
        autostart=bool(raw.get("autostart", False)),
        geometry=raw.get("geometry") or None,
    )
    try:
        s.buffer_ms = max(20, min(300, int(raw.get("buffer_ms", 60))))
    except Exception:
        pass
    s.auto_buffer = bool(raw.get("auto_buffer", True))
    for name, t in (raw.get("targets") or {}).items():
        try:
            s.targets[str(name)] = TargetSettings(
                enabled=bool(t.get("enabled", False)),
                delay_ms=max(0, min(1000, int(t.get("delay_ms", 0)))),
                volume=max(0, min(100, int(t.get("volume", 100)))),
            )
        except Exception:
            continue
    return s


def save(s: Settings) -> None:
    path = settings_path()
    data = asdict(s)
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:
        log.warning("could not save settings: %s", exc)
