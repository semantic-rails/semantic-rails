"""semantic_rails._not_built: the one typed failure of a function the build has not made real yet.

The class is re-exported by `semantic_rails.api`, where a caller catches it
(`from semantic_rails.api import NotBuiltYet`). It lives in this module, which imports nothing, so
that every module of the new engine can raise it without importing `api.py`, which imports them.
It goes when every function is real.
"""

from __future__ import annotations


class NotBuiltYet(NotImplementedError):  # only while the build is under way
    function: str  # the function's name: "query"
    stage: str  # what is missing: "band 2"

    def __init__(self, function: str, stage: str) -> None:
        super().__init__(function, stage)
        self.function = function
        self.stage = stage
