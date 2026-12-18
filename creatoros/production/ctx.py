"""What a step handler receives and returns. Shared by the worker side and the local executor."""
from __future__ import annotations

import dataclasses
import json
import os
from typing import Any


@dataclasses.dataclass
class In:
    """One input artefact, already on local disk."""
    type: str
    path: str
    sha: str
    meta: dict

    def json(self):
        with open(self.path) as f:
            return json.load(f)

    def text(self) -> str:
        with open(self.path) as f:
            return f.read()


@dataclasses.dataclass
class Out:
    """One output. Either a file the handler wrote, or JSON/text for the wrapper to write."""
    path: str | None = None
    json: Any = None
    text: str | None = None
    meta: dict = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class Ctx:
    inputs: dict            # slot -> In, or list[In] for "type[]" slots
    config: dict
    work: str               # a private, empty folder for this run
    item: dict | None       # the item this run is for, when the node runs once per item
    files: dict             # sha -> local path of every file referenced by the item or JSON inputs

    def file(self, sha: str) -> str:
        try:
            return self.files[sha]
        except KeyError:
            raise RuntimeError(f"file {sha[:12]} was not provided to this step") from None

    def out(self, name: str) -> str:
        return os.path.join(self.work, name)
