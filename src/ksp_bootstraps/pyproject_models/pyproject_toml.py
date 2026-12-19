from typing import Protocol, Generic
from pathlib import Path

from .kivy_school.apple import MacOSProtocol, IosProtocol, AppleProtocol
from .kivy_school.gradle import AndroidProtocol
from .kivy_school.windows import WindowsProtocol

class PyProjectProtocol(Protocol):

    @property
    def name(self) -> str: ...


class KivySchoolProtocol(Protocol):

    @property
    def app_name(self) -> str | None: ...

    @property
    def android(self) -> AndroidProtocol | None: ...

    @property
    def apple(self) -> AppleProtocol | None: ...

    @property
    def windows(self) -> WindowsProtocol | None: ...

    



class ToolProtocol(Protocol):

    @property
    def kivy_school(self) -> KivySchoolProtocol | None: ...




class PyProjectTomlProtocol(Protocol):

    @property
    def project(self) -> PyProjectProtocol: ...

    @property
    def tool(self) -> ToolProtocol: ...
    
    