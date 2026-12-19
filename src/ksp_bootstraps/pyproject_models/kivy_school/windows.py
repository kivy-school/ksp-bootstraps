from pathlib import Path
from typing import Protocol, Sequence


class WindowsProtocol(Protocol):

    @property
    def icon(self) -> str | None: ...

    @property
    def python_version(self) -> str | None: ...

    @property
    def require_admin(self) -> bool: ...

    @property
    def include_files(self) -> Sequence[tuple[str, list[str]]]: ...

    @property
    def pre_build(self) -> Path | None: ...

    @property
    def post_build(self) -> Path | None: ...

    @property
    def byte_compile_python(self) -> bool: ...

    @property
    def include_tkinter(self) -> bool: ...
