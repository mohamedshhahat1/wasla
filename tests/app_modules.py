"""The source of every module in the `app` package, by module name.

For tests that ask a question about all of the code. They find it the way Python
does - through the import system - rather than by a path, so a module that moves
is still read, and one named in a test is named by the object it defines.
"""

from __future__ import annotations

import importlib.util
import pkgutil
from functools import cache
from importlib.abc import InspectLoader

import app


@cache
def app_modules() -> dict[str, str]:
    """Module name to source. Packages are imported to be walked; modules are not."""
    found: dict[str, str] = {}
    names = [
        app.__name__,
        *(info.name for info in pkgutil.walk_packages(app.__path__, f"{app.__name__}.")),
    ]
    for name in names:
        spec = importlib.util.find_spec(name)
        assert spec is not None and isinstance(spec.loader, InspectLoader), name
        source = spec.loader.get_source(name)
        assert source is not None, name
        found[name] = source
    assert len(found) > 1, "no application modules were found"
    return found
