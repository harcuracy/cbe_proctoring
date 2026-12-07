"""Bounded repository protocol shared by the API and separate execution service."""
import base64
import re
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_REPOSITORY_BYTES = 600_000


class LabModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def safe_path(value):
    parts = value.split("/")
    return (len(value) <= 160 and len(parts) <= 8 and all(
        part not in ("", ".", "..", ".git", ".env") and re.fullmatch(r"[A-Za-z0-9_.-]+", part) for part in parts))


class RepositoryFile(LabModel):
    path: Annotated[str, Field(min_length=1, max_length=160)]
    content: Annotated[str, Field(max_length=350_000)]
    encoding: Literal["utf8", "base64"] = "utf8"

    @model_validator(mode="after")
    def valid(self):
        if not safe_path(self.path):
            raise ValueError("Use a relative repository path without traversal or reserved directories")
        try:
            data = base64.b64decode(self.content, validate=True) if self.encoding == "base64" else self.content.encode("utf-8")
        except (ValueError, UnicodeError):
            raise ValueError("Invalid file encoding") from None
        if len(data) > 250_000:
            raise ValueError("Each file must be at most 250 KB")
        return self


class Repository(LabModel):
    files: Annotated[list[RepositoryFile], Field(min_length=1, max_length=80)]

    @model_validator(mode="after")
    def bounded(self):
        names = [file.path.casefold() for file in self.files]
        if len(set(names)) != len(names):
            raise ValueError("Repository paths must be unique, including case")
        if any(any(name.startswith(other + "/") for other in names if other != name) for name in names):
            raise ValueError("A file cannot also be a directory")
        if sum(len(file.content.encode()) for file in self.files) > MAX_REPOSITORY_BYTES:
            raise ValueError("Keep repository contents within 600 KB")
        return self


class RunnerRequest(Repository):
    run_id: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
    kind: Literal["command", "check", "final_check"]
    command: Annotated[str, Field(min_length=1, max_length=600)]
    profile: Literal["mlops-pipeline-v1"]
