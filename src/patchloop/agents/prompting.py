"""Prompt pieces shared by the agents: how code and long texts are shown to the model."""

from collections.abc import Collection, Sequence

from patchloop.context.files import ContextFile


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + " ..."


def code_section(files: Sequence[ContextFile], read_only: Collection[str] = ()) -> str:
    """The `## Code` part of a prompt. Each file says whether the model may rewrite it."""

    def kind(f: ContextFile) -> str:
        return "read-only" if f.path in read_only else "full" if f.whole else "excerpt"

    blocks = [f"### FILE {f.path} ({kind(f)})\n{f.text}\n### END FILE" for f in files]
    return "## Code\n" + ("\n\n".join(blocks) or "(no files could be read)")
