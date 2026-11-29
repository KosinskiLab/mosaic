"""
Import files into session files that are not open in the application.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

import os
from typing import NamedTuple

from .. import parallel
from ..commands.session import Session

__all__ = []


class _AddResult(NamedTuple):
    paths: dict[str, str]
    added: dict[str, int]
    errors: dict[str, str]


def _add_to_session(
    session_path: str,
    files: list[str],
    sampling_rate: float | None = None,
    offset: float = 0.0,
    replace: bool = False,
) -> tuple[str, int]:
    """Import *files* into the session file at *session_path*.

    Parameters
    ----------
    session_path : str
        Session file to read and rewrite.
    files : list of str
        Files to import.
    sampling_rate : float, optional
        Sampling rate applied to the imported points. Defaults to the
        file's own.
    offset : float, optional
        Offset subtracted after scaling.
    replace : bool, optional
        Remove earlier imports of the same files first.

    Returns
    -------
    tuple of (str, int)
        Path written and number of objects added.
    """
    session = Session(quiet=True)
    session.load_session(session_path)

    if replace:
        sources = {os.path.realpath(f) for f in files}
        stale = [g for g in session.resolve("*") if g._meta.get("source") in sources]
        session.remove(stale)

    added = 0
    for filepath in files:
        added += len(
            session.open(
                filepath,
                offset=offset,
                scale=sampling_rate,
                sampling_rate=sampling_rate,
            )
        )
    return session.save_session(session_path), added


def _add_to_sessions(
    plan: dict[str, list[str]],
    sampling_rate: float | None = None,
    offset: float = 0.0,
    replace: bool = False,
) -> _AddResult:
    """Import the files planned for each session path into that session file.

    Parameters
    ----------
    plan : dict
        Maps session paths to the files to import into them.
    sampling_rate : float, optional
        Sampling rate applied to the imported points.
    offset : float, optional
        Offset subtracted after scaling.
    replace : bool, optional
        Remove earlier imports of the same files first.

    Returns
    -------
    _AddResult
        Written paths, objects added and error messages per session.
    """
    result = _AddResult({}, {}, {})
    for i, (session_path, files) in enumerate(plan.items()):
        parallel.report_progress(
            current=i, total=len(plan), message=os.path.basename(session_path)
        )
        try:
            written, added = _add_to_session(
                session_path, files, sampling_rate, offset, replace
            )
        except Exception as exc:
            result.errors[session_path] = str(exc)
            continue
        result.paths[session_path] = written
        result.added[written] = added
    return result
