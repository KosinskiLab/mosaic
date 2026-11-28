"""
Brush selection for the Erase tool.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

import numpy as np

__all__ = ["faces_in_brush"]


def faces_in_brush(faces: np.ndarray, indices: np.ndarray) -> np.ndarray:
    """Return which faces lie fully inside the brush.

    Parameters
    ----------
    faces : np.ndarray
        Triangles, shape (M, 3).
    indices : np.ndarray
        Vertices inside the brush.

    Returns
    -------
    np.ndarray
        Boolean mask over ``faces``, True where all three vertices are inside.
    """
    return np.isin(faces, indices).all(axis=1)
