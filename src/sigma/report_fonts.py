"""Provision and stage exact Report fonts without system font-name lookup."""

from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from PIL import ImageFont

# Static faces and license files pinned to immutable upstream Git commits
# and blob identities. Downloads happen only during explicit macOS setup.
_NOTO = (
    "https://raw.githubusercontent.com/notofonts/noto-fonts/"
    "ffebf8c1ee449e544955a7e813c54f9b73848eac/"
)
_LATO = (
    "https://raw.githubusercontent.com/googlefonts/LatoGFVersion/"
    "080cb69711ca050d91e9c866e58df7a73095c69a/"
)
_ASSETS = {
    "NotoSerif-Regular.ttf": (
        _NOTO + "hinted/ttf/NotoSerif/NotoSerif-Regular.ttf",
        "8ef59c11cbdad66a73a9b4ea381ec3e5dcf45faf",
    ),
    "NotoSerif-Bold.ttf": (
        _NOTO + "hinted/ttf/NotoSerif/NotoSerif-Bold.ttf",
        "3d1ffeba22aaf475e37f231b8e159dacab0fe4f9",
    ),
    "NotoSerif-Italic.ttf": (
        _NOTO + "hinted/ttf/NotoSerif/NotoSerif-Italic.ttf",
        "c6463b3e2af4fccc50f7da860196edfb5bd25b9c",
    ),
    "NotoSerif-BoldItalic.ttf": (
        _NOTO + "hinted/ttf/NotoSerif/NotoSerif-BoldItalic.ttf",
        "802a235f2117565bcb8f366a9fbada205193324f",
    ),
    "Lato-Regular.ttf": (
        _LATO + "src/Lato-Regular.ttf",
        "adbfc467d2d0dd5cdf2b942e5d0cf3aab2b73c3a",
    ),
    "Lato-Bold.ttf": (
        _LATO + "src/Lato-Bold.ttf",
        "ef5ae3b43e99637fe8c09fe8eafd2302df88759e",
    ),
    "Lato-Italic.ttf": (
        _LATO + "src/Lato-Italic.ttf",
        "b23256ff5326c7145e9b9d28f9282ee35377e57b",
    ),
    "Lato-BoldItalic.ttf": (
        _LATO + "src/Lato-BoldItalic.ttf",
        "664cd02c15945943b7ff44ed271e65dd77bbefb0",
    ),
    "NotoSerif-OFL.txt": (_NOTO + "LICENSE", "c82d72e422e2d08c5ab439b6bac7c2177ea0c565"),
    "Lato-OFL.txt": (_LATO + "src/OFL.txt", "6d2c4160b08f4816132ff0dd8471a4418cc52c5c"),
}
_FACES = tuple(name for name in _ASSETS if name.endswith(".ttf"))
_MAX_ASSET = 2_000_000


def _cache() -> Path:
    return Path.home() / "Library" / "Application Support" / "SIGMA" / "report-fonts"


def _identity(data: bytes) -> str:
    # Git object identity, not a new cryptographic signature scheme.
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()


def _verified(path: Path, expected: str) -> bool:
    try:
        return (
            path.is_file()
            and path.stat().st_size <= _MAX_ASSET
            and _identity(path.read_bytes()) == expected
        )
    except OSError:
        return False


def install_macos_fonts() -> None:
    """Explicit setup only: bounded, verified downloads, then atomic installation."""
    cache = _cache()
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, (url, expected) in _ASSETS.items():
        target = cache / name
        if _verified(target, expected):
            continue
        with urlopen(url, timeout=30) as response:
            data = response.read(_MAX_ASSET + 1)
        if len(data) > _MAX_ASSET or _identity(data) != expected:
            raise RuntimeError(f"Report font dependency integrity check failed: {name}")
        with NamedTemporaryFile(dir=cache, delete=False) as temporary:
            staged = Path(temporary.name)
            temporary.write(data)
        try:
            staged.replace(target)
        finally:
            staged.unlink(missing_ok=True)


def _linux_font_root() -> Path:
    return Path("/usr/share/fonts/truetype")


def _valid_linux_face(path: Path) -> bool:
    """Check that a packaged face is readable and matches the required family/style."""
    family, style = path.stem.split("-", 1)
    expected = (
        "Noto Serif" if family == "NotoSerif" else family,
        style.replace("BoldItalic", "Bold Italic"),
    )
    try:
        if not path.is_file() or path.stat().st_size > _MAX_ASSET:
            return False
        font = ImageFont.truetype(str(path), 12)
        return font.getname() == expected
    except (OSError, ValueError):
        return False


def require_fonts() -> tuple[Path, ...]:
    """Read-only, no network or provider work; fail before paid generation."""
    from sigma.projects import ProjectError

    if sys.platform == "darwin":
        paths = tuple(_cache() / name for name in _FACES)
        missing = [path.name for path in paths if not _verified(path, _ASSETS[path.name][1])]
        remedy = "run ./sigma setup"
    else:
        root = _linux_font_root()
        paths = tuple(
            root / ("noto" if name.startswith("Noto") else "lato") / name for name in _FACES
        )
        missing = [path.name for path in paths if not _valid_linux_face(path)]
        remedy = "install fonts-noto-core and fonts-lato"
    if missing:
        raise ProjectError(
            f"Required Report fonts are missing or invalid ({', '.join(missing)}); {remedy}. "
            "The accepted source remains unchanged."
        )
    return paths


def stage_fonts(directory: Path) -> None:
    """Stage allowlisted exact faces beside the temporary TeX source."""
    for path in require_fonts():
        shutil.copyfile(path, directory / path.name)


if __name__ == "__main__":
    if sys.platform == "darwin":
        install_macos_fonts()
        faces = require_fonts()
        print(f"Report fonts verified: {len(faces)} static Noto Serif and Lato faces.", flush=True)
