"""
Implements geometric surface models for point cloud data. This includes
parameteric as well as non-parametric triangular-mesh based approaches.

Children of the underlying abstract Parametrization class, also define
means for equidistant sampling and computation of normal vectors.
Furthermore, there are amenable to native python pickling.

Copyright (c) 2024-2026 European Molecular Biology Laboratory

Author: Valentin Maurer <valentin.maurer@embl-hamburg.de>
"""

import warnings
from abc import ABC, abstractmethod
from os import PathLike
from typing import TYPE_CHECKING

import igl
import numpy as np
from scipy import interpolate, optimize

from . import meshing, utils

if TYPE_CHECKING:
    import open3d

__all__ = [
    "RBF",
    "AlphaShape",
    "BallPivoting",
    "Cylinder",
    "Ellipsoid",
    "FlyingEdges",
    "PoissonMesh",
    "ShrinkWrap",
    "Sphere",
    "SplineCurve",
]


class Parametrization(ABC):
    """Abstract base class to represent picklable parametrizations."""

    def __init__(self, *args, **kwargs):
        pass

    @abstractmethod
    def fit(self, positions: np.ndarray, *args, **kwargs) -> "Parametrization":
        """
        Fit a parametrization to a point cloud.

        Parameters
        ----------
        positions : np.ndarray
            Point coordinates with shape (n x 3)
        *args : List
            Additional arguments
        **kwargs : Dict
            Additional keywoard arguments.

        Returns
        -------
        Parametrization
            Parametrization instance.
        """

    @abstractmethod
    def sample(self, n_samples: int, normal_offset: float = 0.0, *args, **kwargs):
        """
        Samples points from the surface of the parametrization.

        Parameters
        ----------
        n_samples : int
            Number of samples to draw
        normal_offset : float, optional
            Offset points by normal_offset times their normal vector.
        *args : List
            Additional arguments
        **kwargs : Dict
            Additional keywoard arguments.

        Returns
        -------
        np.ndarray
            Point coordinates (n, 3).
        """

    @abstractmethod
    def compute_normal(self, positions: np.ndarray, *args, **kwargs):
        """
        Compute the normal vector at a given point on the surface.

        Parameters
        ----------
        points : np.ndarray
            Points on the surface with shape n x d

        Returns
        -------
        np.ndarray
            Normal vectors at the given points
        """

    @abstractmethod
    def points_per_sampling(
        self, sampling_density: float, normal_offset: float | None = None
    ) -> int:
        """
        Computes the approximate number of random samples
        required to achieve a given spatial sampling_density.

        Parameters
        ----------
        sampling_density : float
            Average distance between points.
        normal_offset : float, optional
            Compute number of samples on offset parametrization, instead of current.

        Returns
        -------
        int
            Number of required random samples.
        """

    def compute_distance(self, points: np.ndarray, **kwargs) -> np.ndarray:
        """
        Computes the distance between points and the parameterization.

        Parameters
        ----------
        points : np.ndarray
            Array of coordinates (n, d).

        Returns
        -------
        np.ndarray
            Distances between points and the parametrization.
        """
        samples = self.sample(n_samples=points.shape[0] * 4)
        distances, _ = utils.find_closest_points(samples, points, k=2)
        return distances


class Sphere(Parametrization):
    """
    Parametrize a point cloud as sphere.

    Parameters
    ----------
    radius : np.ndarray
        Radius of the sphere
    center : np.ndarray
        Center of the sphere along each axis.
    """

    def __init__(self, radius: np.ndarray, center: np.ndarray):
        self.radius = radius
        self.center = center

    @classmethod
    def fit(cls, positions: np.ndarray, **kwargs) -> "Sphere":
        """Fit a sphere to a point cloud using least-squares.

        Parameters
        ----------
        positions : np.ndarray
            Point coordinates with shape (n, 3).

        Returns
        -------
        Sphere
            Fitted sphere with estimated radius and center.
        """
        positions = np.asarray(positions, dtype=np.float64)
        A = np.column_stack((2 * positions, np.ones(len(positions))))
        b = (positions**2).sum(axis=1)

        x, res, _, _ = np.linalg.lstsq(A, b, rcond=None)

        radius = np.sqrt(x[0] ** 2 + x[1] ** 2 + x[2] ** 2 + x[3])
        return cls(radius=radius, center=x[:3])

    def sample(
        self, n_samples: int, normal_offset: float = 0.0, **kwargs
    ) -> np.ndarray:
        """
        Samples points from the surface of a sphere.

        Parameters
        ----------
        n_samples : int
            Number of samples to draw
        normal_offset : float, optional
            Offset points by normal_offset times their normal vector.

        Returns
        -------
        np.ndarray
            Point coordinates (n, 3).
        """
        radius = self.radius

        indices = np.arange(0, n_samples, dtype=float) + 0.5
        phi = np.arccos(1 - 2 * indices / n_samples)
        theta = np.pi * (1 + 5**0.5) * indices

        if normal_offset is not None:
            radius = radius + normal_offset

        positions_xyz = np.column_stack(
            [np.cos(theta) * np.sin(phi), np.sin(theta) * np.sin(phi), np.cos(phi)]
        )
        positions_xyz = np.multiply(positions_xyz, radius)
        return np.add(positions_xyz, self.center)

    def compute_normal(self, points: np.ndarray) -> np.ndarray:
        normals = (points - self.center) / self.radius
        return _normalize(normals)

    def compute_distance(self, points: np.ndarray, **kwargs) -> np.ndarray:
        centered = np.linalg.norm(points - self.center, axis=1)
        return np.abs(centered - self.radius)

    def points_per_sampling(
        self, sampling_density: float, normal_offset: float | None = None
    ) -> int:
        radius = self.radius
        if normal_offset is not None:
            radius = radius + normal_offset
        return int(4 * np.ceil(np.power(radius / sampling_density, 2)))


class Ellipsoid(Parametrization):
    """
    Parametrize a point cloud as ellipsoid.

    Parameters
    ----------
    radii : np.ndarray
        Radii of the ellipse along each axis
    center : np.ndarray
        Center of the ellipse along each axis
    orientations : np.ndarray
        Square orientation matrix
    """

    def __init__(self, radii: np.ndarray, center: np.ndarray, orientations: np.ndarray):
        self.radii = np.asarray(radii)
        self.center = np.asarray(center)
        self.orientations = np.asarray(orientations)

    @classmethod
    def fit(cls, positions: np.ndarray, **kwargs) -> "Ellipsoid":
        """Fit an ellipsoid to a point cloud.

        Uses eigenvalue decomposition to solve for the three semi-axis
        radii, center, and orientation matrix.

        Parameters
        ----------
        positions : np.ndarray
            Point coordinates with shape (n, 3).

        Returns
        -------
        Ellipsoid
            Fitted ellipsoid with estimated radii, center, and orientation.
        """
        # Adapted from https://de.mathworks.com/matlabcentral/fileexchange/24693-ellipsoid-fit
        positions = np.asarray(positions, dtype=np.float64)
        if positions.shape[1] != 3 or len(positions.shape) != 2:
            raise NotImplementedError(
                "Only three-dimensional point clouds are supported."
            )

        x, y, z = positions[:, 0], positions[:, 1], positions[:, 2]
        D = np.array(
            [
                x * x + y * y - 2 * z * z,
                x * x + z * z - 2 * y * y,
                2 * x * y,
                2 * x * z,
                2 * y * z,
                2 * x,
                2 * y,
                2 * z,
                1 - 0 * x,
            ]
        )
        d2 = np.array(x * x + y * y + z * z).T
        u = np.linalg.solve(D.dot(D.T), D.dot(d2))
        v = np.concatenate(
            [
                np.array([u[0] + 1 * u[1] - 1]),
                np.array([u[0] - 2 * u[1] - 1]),
                np.array([u[1] - 2 * u[0] - 1]),
                u[2:],
            ],
            axis=0,
        ).flatten()
        A = np.array(
            [
                [v[0], v[3], v[4], v[6]],
                [v[3], v[1], v[5], v[7]],
                [v[4], v[5], v[2], v[8]],
                [v[6], v[7], v[8], v[9]],
            ]
        )
        center = np.linalg.solve(-A[:3, :3], v[6:9])
        T = np.eye(4)
        T[3, :3] = center.T

        R = T.dot(A).dot(T.T)
        evals, evecs = np.linalg.eig(R[:3, :3] / -R[3, 3])
        radii = np.sign(evals) * np.sqrt(1.0 / np.abs(evals))
        return cls(radii=radii, center=center, orientations=evecs)

    def sample(
        self, n_samples: int, normal_offset: float = 0.0, **kwargs
    ) -> np.ndarray:
        """
        Samples points from the surface of an ellisoid.

        Parameters
        ----------
        n_samples : int
            Number of samples to draw
        normal_offset : float, optional
            Offset points by normal_offset times their normal vector.

        Returns
        -------
        np.ndarray
            Point coordinates (n, 3).
        """
        radii = self.radii
        if normal_offset is not None:
            radii = [x + normal_offset for x in radii]

        points = Sphere(center=(0, 0, 0), radius=1).sample(n_samples) * radii

        # For each point, find lambda such that the point lies on ellipsoid
        # This is solving: (λx)²/a² + (λy)²/b² + (λz)²/c² = 1
        lambda_vals = 1.0 / np.sqrt(np.sum((points / radii) ** 2, axis=1))
        positions_xyz = points * lambda_vals[:, np.newaxis]
        return positions_xyz.dot(self.orientations.T) + self.center

    def compute_normal(self, points: np.ndarray) -> np.ndarray:
        norm_points = (points - self.center).dot(np.linalg.inv(self.orientations.T))

        normals = np.divide(np.multiply(norm_points, 2), np.square(self.radii))
        normals = np.dot(normals, self.orientations.T)
        return _normalize(normals)

    def compute_distance(self, points: np.ndarray, **kwargs) -> float:
        # Approximate as projected deviation from unit sphere
        norm_points = (points - self.center).dot(np.linalg.inv(self.orientations.T))
        norm_points /= np.linalg.norm(norm_points / self.radii, axis=1)[:, None]
        norm_points = np.dot(norm_points, self.orientations.T) + self.center
        return np.linalg.norm(points - norm_points, axis=1)

    def points_per_sampling(
        self, sampling_density: float, normal_offset: float | None = None
    ) -> int:
        area_points = np.pi * np.square(sampling_density)

        radii = self.radii
        if normal_offset is not None:
            radii = [x + normal_offset for x in radii]

        area_ellipsoid = np.power(radii[0] * radii[1], 1.6075)
        area_ellipsoid += np.power(radii[0] * radii[2], 1.6075)
        area_ellipsoid += np.power(radii[1] * radii[2], 1.6075)

        area_ellipsoid = np.power(np.divide(area_ellipsoid, 3), 1 / 1.6075)
        area_ellipsoid *= 4 * np.pi

        n_points = np.ceil(np.divide(area_ellipsoid, area_points))
        return int(n_points)


class Cylinder(Parametrization):
    """
    Parametrize a point cloud as a cylinder.

    Parameters
    ----------
    centers : np.ndarray
        Center coordinates of the cylinder in X, Y, and Z.
    orientations : np.ndarray
        Orientation matrix (direction vectors).
    radius : float
        Radius of the cylinder.
    height : float
        Height of the cylinder.
    """

    def __init__(
        self,
        centers: np.ndarray,
        orientations: np.ndarray,
        radius: float,
        height: float,
    ):
        self.centers = np.asarray(centers, dtype=np.float64)
        self.orientations = np.asarray(orientations, dtype=np.float64)
        self.radius = float(radius)
        self.height = float(height)
        self._mesh = self._build_mesh()

    @staticmethod
    def _compute_initial_guess(
        positions: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """
        Compute initial guess for cylinder parameters using PCA.

        Parameters
        ----------
        positions : np.ndarray
            Input point cloud positions.

        Returns
        -------
        center : np.ndarray
            Initial guess for cylinder center.
        direction : np.ndarray
            Initial guess for cylinder axis direction.
        radius : float
            Initial guess for cylinder radius.
        """
        center = np.mean(positions, axis=0)
        positions = positions - center

        cov_mat = np.cov(positions, rowvar=False)
        evals, evecs = np.linalg.eigh(cov_mat)

        best = None
        for i in range(3):
            direction = evecs[:, i]
            perp = positions - np.outer(positions @ direction, direction)

            perp_norms = np.linalg.norm(perp, axis=1)
            radius = np.sqrt(np.mean(perp_norms**2))
            residual = np.sum((perp_norms - radius) ** 2)
            if best is None or residual < best[0]:
                best = (residual, direction, radius)

        _, direction, radius = best
        return center, direction, radius

    @classmethod
    def fit(cls, positions: np.ndarray, **kwargs) -> "Cylinder":
        """Fit a cylinder to a point cloud.

        Uses PCA for the initial axis estimate, then refines center,
        direction, and radius via constrained optimization (SLSQP).

        Parameters
        ----------
        positions : np.ndarray
            Point coordinates with shape (n, 3).

        Returns
        -------
        Cylinder
            Cylinder with estimated center, orientation, radius and height.
        """
        positions = np.asarray(positions, dtype=np.float64)
        if positions.shape[1] != 3 or len(positions.shape) != 2:
            raise ValueError("Input must be a Nx3 point cloud.")

        center_init, direction_init, radius_init = cls._compute_initial_guess(positions)
        params_init = np.concatenate([center_init, direction_init, [radius_init]])

        def objective(params: np.ndarray):
            center = params[:3]
            direction = params[3:6]
            radius = params[6]
            direction = direction / np.linalg.norm(direction)
            diff = positions - center
            proj = np.dot(diff, direction)[:, np.newaxis] * direction
            perp = diff - proj
            distances = np.abs(np.linalg.norm(perp, axis=1) - radius)
            return np.sum(distances**2)

        constraint = {"type": "eq", "fun": lambda params: np.sum(params[3:6] ** 2) - 1}
        result = optimize.minimize(
            objective,
            params_init,
            method="SLSQP",
            constraints=[constraint],
            options={"ftol": 1e-8, "maxiter": 1000},
        )

        if not result.success:
            print("Warning: Optimization did not converge!")

        center = result.x[:3]
        direction = result.x[3:6]
        direction = direction / np.linalg.norm(direction)
        radius = abs(result.x[6])

        projected_heights = np.dot(positions - center, direction)
        height = np.max(projected_heights) - np.min(projected_heights)
        v1 = np.eye(3)[int(np.argmin(np.abs(direction)))]
        v1 = v1 - np.dot(v1, direction) * direction
        v1 = v1 / np.linalg.norm(v1)
        v2 = np.cross(direction, v1)
        orientations = np.column_stack([v1, v2, direction])

        # TODO: Fix the projection offset on result.x[:3]
        center = center_init

        return cls(
            centers=center, orientations=orientations, radius=radius, height=height
        )

    def compute_normal(self, points: np.ndarray) -> np.ndarray:
        """
        Compute surface normals for points on the cylinder.

        Parameters
        ----------
        points : np.ndarray
            Input points to compute normals for.

        Returns
        -------
        normals : np.ndarray
            Computed surface normals.
        """
        diff = np.asarray(points) - self.centers
        axis = self.orientations[:, 2]
        perp = diff - np.dot(diff, axis)[:, np.newaxis] * axis
        norms = np.linalg.norm(perp, axis=1, keepdims=True)
        normals = np.where(norms > 1e-6, perp / norms, axis)
        return _normalize(normals)

    def _build_mesh(self) -> "TriangularMesh":
        """Synthesize a watertight triangular mesh matching this cylinder.

        Uses open3d's ``create_cylinder`` (already axis-aligned to z and
        centered), then applies this cylinder's orientation and center. Grid
        resolution follows the sagitta-tolerance law.

        Returns
        -------
        TriangularMesh
            Capped tube mesh in world coordinates.
        """
        import open3d as o3d

        edge = _edge_length_from_curvature(1.0 / self.radius)
        resolution = _n_segments(2.0 * np.pi * self.radius, edge, min_seg=12)
        split = _n_segments(self.height, edge, min_seg=1)

        mesh = o3d.geometry.TriangleMesh.create_cylinder(
            radius=self.radius,
            height=self.height,
            resolution=resolution,
            split=split,
        )
        verts = np.asarray(mesh.vertices).dot(self.orientations.T) + self.centers
        mesh.vertices = o3d.utility.Vector3dVector(verts)
        return TriangularMesh(mesh, repair=False)

    def compute_distance(self, points: np.ndarray, **kwargs) -> np.ndarray:
        """Distance to the cylinder surface via its backing mesh.

        Supports every keyword of ``TriangularMesh.compute_distance``
        (``signed``, ``normals``, ``return_projection``, ``return_indices``,
        ``return_triangles``). Signed distance is well-defined because the
        backing mesh is watertight.

        Parameters
        ----------
        points : np.ndarray
            Query coordinates with shape (n, 3).

        Returns
        -------
        np.ndarray
            Distances (and optional extras) from the backing mesh.
        """
        return self._mesh.compute_distance(points, **kwargs)

    def sample(
        self,
        n_samples: int,
        normal_offset: float = 0.0,
        mesh_init_factor: int = 5,
        **kwargs,
    ) -> np.ndarray:
        """
        Sample points from the surface of a cylinder.

        Parameters
        ----------
        n_samples : int
            Number of samples to draw
        normal_offset : float, optional
            Offset points by normal_offset times their normal vector.
        mesh_init_factor : int, optional
            Number of times the mesh should be initialized for Poisson sampling.
            Five appears to be a reasonable number. Higher values typically yield
            better sampling.

        Returns
        -------
        np.ndarray
            Point coordinates (n, 3).
        """
        radius, height = self.radius, self.height
        if normal_offset is not None:
            radius = radius + normal_offset
            height = height + normal_offset

        base_samples = int(np.ceil(np.sqrt(n_samples)))
        theta = np.linspace(0, 2 * np.pi, base_samples)
        h = np.linspace(-height / 2, height / 2, base_samples)

        mesh = np.asarray(np.meshgrid(theta, h)).reshape(2, -1).T

        # This does not sample the poles so we need _sample_from_chull
        positions_xyz = np.column_stack(
            [
                radius * np.cos(mesh[:, 0]),
                radius * np.sin(mesh[:, 0]),
                mesh[:, 1],
            ]
        )

        positions_xyz = positions_xyz.dot(self.orientations.T) + self.centers
        return _sample_from_chull(
            positions_xyz=positions_xyz,
            mesh_init_factor=mesh_init_factor,
            n_samples=n_samples,
        )

    def points_per_sampling(
        self, sampling_density: float, normal_offset: float | None = None
    ) -> int:
        area_points = np.square(sampling_density)

        radius, height = self.radius, self.height
        if normal_offset is not None:
            radius, height = radius + normal_offset, height + normal_offset
        area = 2 * radius * (radius + height)
        n_points = np.ceil(np.divide(area, area_points))
        return int(n_points)


class RBF(Parametrization):
    """
    Parametrize a point cloud using radial basis functions.

    Parameters
    ----------
    rbf : scipy.interpolate.Rbf
        Radial basis function interpolator instance.
    direction : str
        Direction of interpolation relative to positions.
    grid: Tuple
        2D interpolation grid ranges.
    """

    def __init__(self, rbf: type, direction: str, grid: tuple):
        self.rbf = rbf
        self.grid = grid
        self.direction = direction

    @classmethod
    def fit(
        cls,
        positions: np.ndarray,
        *,
        direction: str = "xz",
        function: str = "linear",
        smooth: int = 5,
        **kwargs,
    ) -> "RBF":
        """Fit a radial basis function interpolant to a point cloud.

        The RBF maps two coordinate axes to the third, controlled by
        ``direction``.

        Parameters
        ----------
        positions : np.ndarray
            Point coordinates with shape (n, 3).
        direction : str
            Plane of the independent axes. ``'xz'`` maps (x, z) -> y,
            ``'yz'`` maps (y, z) -> x, ``'xy'`` maps (x, y) -> z.
        function : str
            Radial basis function type (e.g. ``'linear'``, ``'thin_plate'``,
            ``'multiquadric'``, ``'cubic'``).
        smooth : int
            Smoothing factor passed to the RBF interpolator.

        Returns
        -------
        RBF
            Fitted RBF parametrization.
        """
        swap = (2, 1, 0)
        if direction == "yz":
            swap = (0, 2, 1)
        elif direction == "xy":
            swap = (0, 1, 2)

        sx, sy, sz = swap
        X, Y, Z = positions[:, sx], positions[:, sy], positions[:, sz]
        rbf = interpolate.Rbf(X, Y, Z, function=function, smooth=smooth)

        grid = ((np.min(X), np.max(X)), (np.min(Y), np.max(Y)))
        return cls(rbf=rbf, direction=direction, grid=grid)

    def sample(
        self, n_samples: int, normal_offset: float = 0.0, **kwargs
    ) -> np.ndarray:
        """
        Sample points from the RBF.

        Parameters
        ----------
        n_samples : int
            Number of samples to draw
        normal_offset : float, optional
            Offset points by normal_offset times their normal vector.

        Returns
        -------
        np.ndarray
            Point coordinates (n, 3).
        """
        (xmin, xmax), (ymin, ymax) = self.grid

        n_samples = int(np.ceil(np.sqrt(n_samples)))
        x, y = np.meshgrid(
            np.linspace(xmin, xmax, n_samples), np.linspace(ymin, ymax, n_samples)
        )
        z = self.rbf(x, y)

        positions_xyz = np.vstack((x.ravel(), y.ravel(), z.ravel())).T
        if self.direction == "xz":
            positions_xyz[:, [0, 2]] = positions_xyz[:, [2, 0]]
        elif self.direction == "yz":
            positions_xyz[:, [1, 2]] = positions_xyz[:, [2, 1]]

        if normal_offset != 0:
            positions_xyz = np.add(
                positions_xyz,
                np.multiply(self.compute_normal(positions_xyz), normal_offset),
            )

        return positions_xyz

    def compute_normal(self, points: np.ndarray) -> np.ndarray:
        normals = utils.compute_normals(points, k=15)
        return _normalize(normals)

    def points_per_sampling(
        self, sampling_density: float, normal_offset: float | None = None
    ) -> int:
        (xmin, xmax), (ymin, ymax) = self.grid
        surface_area = (xmax - xmin) * (ymax - ymin)

        n_points = np.ceil(np.divide(surface_area, sampling_density))
        return int(n_points)


class SplineCurve(Parametrization):
    """
    Parametrize a point cloud as a spline curve.

    Parameters
    ----------
    positions : np.ndarray
        Control points defining the spline curve
    """

    def __init__(self, positions: np.ndarray, order: int = 1, **kwargs):
        self.positions = np.asarray(positions)

        params = self._compute_params()
        if order == 3:
            self._splines = [
                interpolate.CubicSpline(params, self.positions[:, i])
                for i in range(self.positions.shape[1])
            ]
        else:
            self._splines = [
                interpolate.UnivariateSpline(params, self.positions[:, i], k=order)
                for i in range(self.positions.shape[1])
            ]

    def _compute_params(self) -> np.ndarray:
        diff = np.diff(self.positions, axis=0)
        chord_lengths = np.linalg.norm(diff, axis=1)
        cumulative = np.concatenate(([0], np.cumsum(chord_lengths)))
        return cumulative / cumulative[-1]

    @classmethod
    def fit(cls, positions: np.ndarray, *, order: int = 1, **kwargs) -> "SplineCurve":
        """Fit a spline curve through a point cloud.

        Parameters
        ----------
        positions : np.ndarray
            Control points with shape (n, 3). Order along the
            curve is inferred from cumulative chord lengths.
        order : int
            Spline degree. ``1`` = linear, ``3`` = cubic spline.

        Returns
        -------
        SplineCurve
            Fitted spline curve.
        """
        return cls(positions=np.asarray(positions, dtype=np.float64), order=order)

    def sample(
        self, n_samples: int, normal_offset: float = 0.0, **kwargs
    ) -> np.ndarray:
        t = np.linspace(0, 1, n_samples)
        positions_xyz = np.column_stack([spline(t) for spline in self._splines])

        if normal_offset != 0:
            normals = self.compute_normal(positions_xyz)
            positions_xyz = np.add(positions_xyz, np.multiply(normals, normal_offset))

        return positions_xyz

    def compute_normal(self, points: np.ndarray) -> np.ndarray:
        params = np.linspace(0, 1, len(points))
        tangents = np.column_stack(
            [spline.derivative()(params) for spline in self._splines]
        )
        tangents /= np.linalg.norm(tangents, axis=1)[:, np.newaxis]
        normals = np.zeros_like(tangents)
        normals[:, 0] = -tangents[:, 1]
        normals[:, 1] = tangents[:, 0]
        degenerate = np.linalg.norm(normals, axis=1) < 1e-6
        if degenerate.any():
            refs = np.eye(3)[np.argmin(np.abs(tangents[degenerate]), axis=1)]
            t = tangents[degenerate]
            normals[degenerate] = refs - np.sum(refs * t, axis=1, keepdims=True) * t
        return _normalize(normals)

    def points_per_sampling(
        self, sampling_density: float, normal_offset: float | None = None
    ) -> int:
        curve_points = self.sample(1000)
        segments = curve_points[1:] - curve_points[:-1]
        length = np.sum(np.linalg.norm(segments, axis=1))
        n_points = int(np.ceil(length / sampling_density))
        return n_points


class TriangularMesh(Parametrization):
    """
    Represent a point cloud as triangular mesh.

    Parameters
    ----------
    mesh : open3d.cpu.pybind.geometry.TriangleMesh
        Triangular mesh.
    """

    _defects = None

    def __init__(self, mesh: "open3d.geometry.TriangleMesh", repair: bool = True):
        self.mesh = mesh

        # We make sure the mesh is clean here to avoid segfaults from
        # ill-defined meshes during curvature or distance computation
        if repair:
            if meshing.utils._nonmanifold_edges(np.asarray(self.mesh.triangles)):
                self.mesh.remove_non_manifold_edges()
            self.mesh.remove_degenerate_triangles()
            self.mesh.remove_duplicated_triangles()
            pillow = meshing.utils._pillows(np.asarray(self.mesh.triangles))
            if pillow.any():
                self.mesh.remove_triangles_by_mask(pillow)
            self.mesh.remove_unreferenced_vertices()
            self.mesh.remove_duplicated_vertices()
        self._orient()

    def orient_outward(self) -> None:
        """Turn closed pieces so their normals point outward."""
        self._orient(outward=True)
        return None

    def _orient(self, outward: bool = False) -> None:
        """Make winding consistent, keeping each piece's side unless ``outward``."""
        import open3d as o3d

        faces = np.asarray(self.mesh.triangles)
        if outward:
            oriented = _orient_closed_outward(np.asarray(self.mesh.vertices), faces)
        else:
            oriented = meshing.repair._orient_consistently(faces)
        if not np.array_equal(oriented, faces):
            self.mesh.triangles = o3d.utility.Vector3iVector(oriented)
            if self.mesh.has_vertex_normals():
                self.mesh.compute_vertex_normals()
        return None

    def to_file(self, file_path: str | PathLike[str]):
        from os.path import splitext

        ext = splitext(file_path)[1].lower()
        if ext in (".tsi", ".q"):
            from .formats.writer import write_topology_file
            from .meshing.utils import to_tsi

            data = to_tsi(self.vertices, self.triangles, margin=20)
            return write_topology_file(file_path, data, tsi_format=(ext == ".tsi"))

        import open3d as o3d

        o3d.io.write_triangle_mesh(file_path, self.mesh)

    def subset(self, idx: np.ndarray | list[int]):
        new_vertices = self.vertices[idx].copy()

        old_to_new = np.full(len(self.vertices), -1, dtype=np.int32)
        old_to_new[idx] = np.arange(len(idx))

        triangle_mask = np.all(np.isin(self.triangles, idx), axis=1)
        valid_triangles = self.triangles[triangle_mask]

        new_triangles = old_to_new[valid_triangles].copy()
        new_mesh = meshing.to_open3d(new_vertices, new_triangles)
        return TriangularMesh(new_mesh, repair=False)

    @classmethod
    def from_file(cls, file_path: str | PathLike[str]):
        import open3d as o3d

        return cls(mesh=o3d.io.read_triangle_mesh(file_path), repair=False)

    def __getstate__(self):
        state = {"vertices": self.vertices, "triangles": self.triangles}

        if self.mesh.has_vertex_normals():
            state["vertex_normals"] = np.asarray(self.mesh.vertex_normals)
        if self.mesh.has_vertex_colors():
            state["vertex_colors"] = np.asarray(self.mesh.vertex_colors)
        if self.mesh.has_triangle_normals():
            state["triangle_normals"] = np.asarray(self.mesh.triangle_normals)
        return {k: v.copy() for k, v in state.items()}

    def __setstate__(self, state: dict):
        import open3d as o3d

        mesh = meshing.to_open3d(state["vertices"], state["triangles"])
        attrs = ("vertex_normals", "vertex_colors", "triangle_normals")
        for attr in attrs:
            if attr not in state:
                continue
            setattr(mesh, attr, o3d.utility.Vector3dVector(state.get(attr)))

        self.mesh = mesh
        self._orient()

    @property
    def vertices(self):
        return np.asarray(self.mesh.vertices)

    @property
    def triangles(self):
        return np.asarray(self.mesh.triangles)

    @property
    def defects(self) -> list["meshing.MeshDefect"]:
        """Holes, twisted spots and non-manifold edges left on the mesh."""
        # functools.cached_property locks all instances together before 3.12.
        if self._defects is None:
            self._defects = meshing.check_mesh(self.vertices, self.triangles)
        return self._defects

    @classmethod
    def fit(cls, positions: np.ndarray, **kwargs):
        raise NotImplementedError("Use a subclass (BallPivoting, PoissonMesh, etc.).")

    def sample(
        self,
        n_samples: int,
        mesh_init_factor: bool | None = None,
        normal_offset: float = 0.0,
        **kwargs,
    ) -> np.ndarray:
        """
        Samples points from the Triangular mesh.

        Parameters
        ----------
        n_samples : int
            Number of samples to draw
        normal_offset : float, optional
            Offset points by normal_offset times their normal vector.
        mesh_init_factor : int, optional
            Number of times the mesh should be initialized for Poisson sampling.
            Five appears to be a reasonable number. Higher values typically yield
            better sampling.

        Returns
        -------
        np.ndarray
            Point coordinates (n, 3).
        """
        mesh = self.mesh
        if normal_offset != 0:
            self.mesh.compute_vertex_normals()
            mesh = meshing.to_open3d(
                np.add(self.vertices, normal_offset * np.asarray(mesh.vertex_normals)),
                self.triangles,
            )
        return _sample_from_mesh(mesh, n_samples, mesh_init_factor)

    def _setup_rayscene(self):
        import open3d as o3d

        mesh = o3d.t.geometry.TriangleMesh.from_legacy(self.mesh)
        scene = o3d.t.geometry.RaycastingScene()
        scene_id = scene.add_triangles(mesh)
        return scene, scene_id

    def compute_normal(self, points: np.ndarray) -> np.ndarray:
        import open3d as o3d

        self.mesh.compute_triangle_normals()

        scene, _ = self._setup_rayscene()
        points_tensor = o3d.core.Tensor(points, dtype=o3d.core.Dtype.Float32)
        closest_info = scene.compute_closest_points(points_tensor)

        return _normalize(closest_info["primitive_normals"].numpy())

    def compute_curvature(
        self, curvature: str = "gaussian", radius: int = 5
    ) -> np.ndarray:
        use_k_ring = True
        if radius < 2:
            radius, use_k_ring = 2, False

        pd1, pd2, pv1, pv2, bad_vs = igl.principal_curvature(
            self.vertices, self.triangles, radius=radius, useKring=use_k_ring
        )

        curvature = curvature.lower()
        if curvature == "gaussian":
            return pv1 * pv2
        elif curvature == "mean":
            return (pv1 + pv2) / 2
        else:
            raise ValueError("Only 'gaussian' and 'mean' curvature supported.")

    def compute_vertex_normals(self) -> np.ndarray:
        if not self.mesh.has_vertex_normals():
            self.mesh.compute_vertex_normals()
        return np.asarray(self.mesh.vertex_normals).copy()

    def points_per_sampling(
        self, sampling_density: float, normal_offset: float | None = None
    ) -> int:
        area_per_sample = np.pi * np.square(sampling_density)

        mesh = self.mesh
        if normal_offset is not None:
            self.mesh.compute_vertex_normals()
            mesh = meshing.to_open3d(
                np.add(self.vertices, normal_offset * np.asarray(mesh.vertex_normals)),
                self.triangles,
            )

        n_points = np.ceil(np.divide(mesh.get_surface_area(), area_per_sample))
        return int(n_points)

    def compute_distance(
        self,
        points: np.ndarray,
        normals: np.ndarray = None,
        signed: bool = False,
        return_projection: bool = False,
        return_indices: bool = False,
        return_triangles: bool = False,
        **kwargs,
    ) -> np.ndarray:
        """
        Compute distance to mesh by ray-casting.

        Parameters
        ----------
        points : np.ndarray
            Points to compute distance from or project onto mesh
        normals : np.ndarray, optional
            Normal vectors for projection direction. If None, computes shortest distance.
        signed : bool, optional
            Return signed distances (positive outside, negative inside). Defaults to False.
        return_projection : bool, optional
            Return points projected onto mesh, defaults to False.
        return_indices : bool, optional
            Return vertex indices closest to projection, defaults to False.
        return_triangles : bool, optional
            Return triangles indices hit by raycasting.

        Returns
        -------
        distances : np.ndarray
            Distance to mesh surface for each point.
        projection : np.ndarray, optional
            Projection of each point onto mesh surface.
        indices : np.ndarray, optional
            Closest vertex to projection.
        triangles : np.ndarray, optional
            Triangle indices hit by projection.
        """
        import open3d as o3d

        self.mesh.compute_vertex_normals()
        self.mesh.compute_triangle_normals()

        scene, _ = self._setup_rayscene()

        points_tensor = o3d.core.Tensor(points, dtype=o3d.core.Dtype.Float32)

        if signed:
            dist = scene.compute_signed_distance(points_tensor).numpy()

        if normals is None:
            ret = scene.compute_closest_points(points_tensor)
            projected_points = ret["points"].numpy()
            triangle_indices = ret["primitive_ids"].numpy()
            if not signed:
                dist = np.linalg.norm(points - projected_points, axis=1)
        else:
            rays = o3d.core.Tensor(
                np.hstack([points, normals]), dtype=o3d.core.Dtype.Float32
            )
            hits = scene.cast_rays(rays)

            hit_distance = hits["t_hit"].numpy()
            valid_hits = np.logical_and(hit_distance > 0, np.isfinite(hit_distance))

            n_invalid = valid_hits.size - np.sum(valid_hits)
            if n_invalid > 0:
                warnings.warn(
                    f"{n_invalid} of {valid_hits.size} points did not intersect with "
                    "the mesh. Check the accuracy of the associated normal vectors. "
                    "Falling back to Euclidean distance for those cases."
                )

            projected_points = np.copy(points)
            projected_points[valid_hits] += (
                normals[valid_hits] * hit_distance[valid_hits, np.newaxis]
            )
            triangle_indices = hits["primitive_ids"].numpy()
            dist = hit_distance * np.sign(dist) if signed else hit_distance

        _, vertex_indices = utils.find_closest_points(
            self.vertices, projected_points, k=1
        )

        ret = [dist]
        if return_projection:
            ret.append(projected_points)
        if return_indices:
            ret.append(np.array(vertex_indices))
        if return_triangles:
            ret.append(np.array(triangle_indices))

        if len(ret) == 1:
            return ret[0]
        return ret

    def add_projections(
        self,
        projections: np.ndarray,
        triangle_indices: np.ndarray,
        return_indices: bool = False,
    ) -> tuple["TriangularMesh", np.ndarray]:
        """
        Add projected points to the mesh by splitting triangles.

        Parameters
        ----------
        projections : np.ndarray
            Projections on the mesh surface to add to the mesh.
        triangle_indices : np.ndarray
            Indices of triangles that each point projects onto.
        return_indices : bool, optional
            Whether to return the index of projections in the new mesh.

        Returns
        -------
        mesh : TriangularMesh
            New mesh with valid projections added
        indices : np.ndarray,
            Array of vertex indices for the added points in the new mesh
        """

        keep = np.logical_and(
            triangle_indices >= 0, triangle_indices < self.triangles.shape[0]
        )
        projections = projections[keep]
        triangle_indices = triangle_indices[keep]

        if len(projections) == 0:
            return meshing.to_open3d(self.vertices.copy(), self.triangles.copy())

        n_vertices = self.vertices.shape[0]
        vertices = np.vstack((self.vertices, projections))
        new_indices = np.arange(projections.shape[0]) + n_vertices

        triangles = self.triangles
        triangle_to_points = {}
        for i, tri_idx in enumerate(triangle_indices):
            if tri_idx not in triangle_to_points:
                triangle_to_points[tri_idx] = []
            triangle_to_points[tri_idx].append(i)

        new_triangles = []
        processed_triangles = set()
        for tri_idx, point_indices in triangle_to_points.items():
            v1_idx, v2_idx, v3_idx = triangles[tri_idx]

            processed_triangles.add(tri_idx)

            if len(point_indices) == 1:
                new_vertex_idx = new_indices[point_indices[0]]
                new_triangles.append([v1_idx, v2_idx, new_vertex_idx])
                new_triangles.append([v2_idx, v3_idx, new_vertex_idx])
                new_triangles.append([v3_idx, v1_idx, new_vertex_idx])
                continue

            # Complex case: multiple points in the same triangle
            # Create a Delaunay triangulation of the points plus triangle vertices
            tri_vertices = np.array(
                [vertices[v1_idx], vertices[v2_idx], vertices[v3_idx]]
            )

            point_indices = np.array(point_indices)

            tri_points = projections[point_indices]
            tri_point_indices = new_indices[point_indices]
            all_points = np.vstack((tri_vertices, tri_points))

            # Project points into triangle plan for triangulation
            e1 = tri_vertices[1] - tri_vertices[0]
            normal = np.cross(e1, tri_vertices[2] - tri_vertices[0])

            e1 = e1 / np.linalg.norm(e1)
            e2 = np.cross(normal / np.linalg.norm(normal), e1)
            all_points_2d = np.zeros((all_points.shape[0], 2))
            all_points_2d[:, 0] = np.dot(all_points - tri_vertices[0], e1)
            all_points_2d[:, 1] = np.dot(all_points - tri_vertices[0], e2)

            try:
                from scipy.spatial import Delaunay

                tri = Delaunay(all_points_2d)
                all_indices = np.array(
                    [v1_idx, v2_idx, v3_idx] + tri_point_indices.tolist()
                )

                for simplex in tri.simplices:
                    new_triangles.append(all_indices[simplex])

            except Exception as e:
                warnings.warn(f"Encountered {e}. Falling back to star triangulation.")

                # Fallback: Star triangulation adding each point one by one
                current_triangle_indices = [[v1_idx, v2_idx, v3_idx]]
                for i, new_vertex_idx in enumerate(tri_point_indices):
                    next_triangle_indices = []

                    for t in current_triangle_indices:
                        new_triangles.append([t[0], t[1], new_vertex_idx])
                        new_triangles.append([t[1], t[2], new_vertex_idx])
                        new_triangles.append([t[2], t[0], new_vertex_idx])

                    current_triangle_indices = next_triangle_indices

        for i in range(len(triangles)):
            if i not in processed_triangles:
                new_triangles.append(triangles[i].tolist())

        new_mesh = TriangularMesh(
            meshing.to_open3d(vertices.copy(), np.array(new_triangles).copy())
        )
        if return_indices:
            return new_mesh, new_indices.copy()
        return new_mesh

    def geodesic_distance(
        self,
        target_vertices: np.ndarray,
        source_vertices: np.ndarray = None,
        k: int = 1,
        return_indices: bool = False,
    ) -> tuple[np.ndarray, np.ndarray]:
        """
        Compute geodesic distance from target vertices to their k-nearest
        source vertices on the mesh.

        Parameters
        ----------
        target_vertices : np.ndarray
            Target vertex indices for which to compute distances.
        source_vertices : np.ndarray, optional
            Source vertex indices to compute distances from.
            If None, uses all mesh vertices as sources.
        k : int, optional
            Number of closest source vertices to find for each target vertex.
            Minimum and default value is 1 (nearest neighbor).
        return_indices : bool, optional
            Whether to also return an array of closest vertices in terms of geodesic
            distance. Defaults to False.

        Returns
        -------
        distances: ndarray
            Geodesic distances to k closest sources. Shape is (len(target_vertices), k).
        indices: ndarray, optional
            Corresponding source vertex indices. Shape is (len(target_vertices), k).
        """
        if source_vertices is None:
            source_vertices = np.arange(self.vertices.shape[0])

        k = max(1, min(k, len(source_vertices)))
        source_vertices = np.asarray(source_vertices, dtype=np.int32).ravel()
        target_vertices = np.asarray(target_vertices, dtype=np.int32).ravel()

        k_distances, k_indices = [], []
        for i, tgt_idx in enumerate(target_vertices):
            kwargs = {
                "VT": source_vertices[source_vertices != tgt_idx],
                "VS": np.array([tgt_idx], dtype=np.int32),
            }

            # Faster, we only need to find the closest non-trivial neighbor
            if k == 1:
                kwargs = {"VT": kwargs["VS"], "VS": kwargs["VT"]}

            distances = igl.exact_geodesic(V=self.vertices, F=self.triangles, **kwargs)
            distances = np.atleast_1d(distances)

            sorted_indices = np.argsort(distances)[:k]
            k_distances.append(distances[sorted_indices])
            k_indices.append(source_vertices[sorted_indices])

        k_distances = np.asarray(k_distances)
        if return_indices:
            return k_distances, np.asarray(k_indices)
        return k_distances


class BallPivoting(TriangularMesh):
    @classmethod
    def fit(
        cls,
        positions: np.ndarray,
        radii: tuple[float] = (5.0,),
        max_hole_size: float | None = None,
        target_edge_length: float | None = None,
        smoothness: float = 0.0,
        curvature_weight: float = 0.0,
        pressure: float = 0.0,
        n_smoothing: int = 5,
        k_neighbors: int = 15,
        boundary_ring: int = 0,
        normals: np.ndarray = None,
        **kwargs,
    ) -> "BallPivoting":
        """
        Ball pivoting surface reconstruction.

        Parameters
        ----------
        positions : np.ndarray
            Point coordinates with shape (n, 3).
        radii : tuple of float
            Ball radii for surface reconstruction. Use commas to
            specify multiple radii, e.g. ``(50, 30.5, 10)``.
        max_hole_size : float, optional
            Maximum surface area of holes to triangulate.
            ``None`` fills all holes, ``0`` skips hole filling.
        target_edge_length : float
            Target edge length for remeshing after hole filling.
            ``-1`` uses the average edge length of the mesh.
        smoothness : float
            Controls the balance between position anchoring and curvature
            minimization. 0 = vertices stay in place, 1 = full curvature
            minimization.
        curvature_weight : float
            Weight for triharmonic (higher-order smoothing) energy.
        pressure : float
            Internal mesh pressure along vertex normals.
        n_smoothing : int
            Taubin smoothing iterations applied after mesh creation.
        k_neighbors : int
            Number of neighbors for normal estimation. Decrease for
            small point clouds. Ignored when ``normals`` is given.
        boundary_ring : int
            Number of vertex rings around inferred hole vertices to
            include in fairing.
        normals : np.ndarray, optional
            Precomputed per-point normals with shape (n, 3). When
            provided, internal normal estimation is skipped.

        Returns
        -------
        BallPivoting
            Reconstructed surface mesh.
        """
        import open3d as o3d

        radii = np.asarray(radii).reshape(-1)
        radii = radii[radii > 0]

        positions = np.asarray(positions, dtype=np.float64)
        if normals is None:
            pcd = utils.compute_normals(positions, k=k_neighbors, return_pcd=True)
        else:
            pcd = o3d.geometry.PointCloud()
            pcd.points = o3d.utility.Vector3dVector(positions)
            pcd.normals = o3d.utility.Vector3dVector(
                np.asarray(normals, dtype=np.float64)
            )
        mesh = o3d.geometry.TriangleMesh.create_from_point_cloud_ball_pivoting(
            pcd, o3d.utility.DoubleVector(radii)
        )

        mesh = _drop_small_pieces(mesh)

        # Repair and smooth
        mesh = mesh.remove_non_manifold_edges()
        mesh = mesh.remove_degenerate_triangles()
        mesh = mesh.remove_duplicated_triangles()
        mesh = mesh.remove_unreferenced_vertices()
        mesh = mesh.remove_duplicated_vertices()
        if n_smoothing > 0:
            mesh = mesh.filter_smooth_taubin(number_of_iterations=n_smoothing)

        if np.asarray(mesh.vertices).shape[0] == 0:
            raise ValueError(
                "No vertices for mesh creation. Try increasing ball pivoting radii."
            )

        if max_hole_size == 0:
            return cls(mesh=mesh)

        vs = np.asarray(mesh.vertices, dtype=np.float64)
        fs = np.asarray(mesh.triangles)

        out_fs = meshing.close_holes(vs, fs, max_hole_size)
        n_original_faces = len(fs)
        hole_fids = np.arange(n_original_faces, len(out_fs))

        try:
            mesh = meshing.remesh(meshing.to_open3d(vs, out_fs), target_edge_length)
            new_vs = np.asarray(mesh.vertices, dtype=np.float64)
            new_fs = np.asarray(mesh.triangles)

            _, face_ids, _ = igl.point_mesh_squared_distance(
                new_vs, vs, out_fs.astype(np.int64)
            )
            vids = np.where(np.isin(face_ids, hole_fids))[0]
        except (ValueError, RuntimeError) as e:
            warnings.warn(
                f"Remeshing failed: {e}. Falling back to Liepa triangulation."
            )
            new_vs, new_fs, vids = _fill_by_refinement(vs, fs, out_fs, max_hole_size)

        if len(vids) > 0:
            new_vs = meshing.fair_mesh(
                new_vs,
                new_fs,
                vids,
                smoothness=smoothness,
                curvature_weight=curvature_weight,
                pressure=pressure,
                n_ring=boundary_ring,
            )
        return cls(mesh=_drop_small_pieces(meshing.to_open3d(new_vs, new_fs)))


class PoissonMesh(TriangularMesh):
    @classmethod
    def fit(
        cls,
        positions: np.ndarray,
        voxel_size: float = 1,
        depth: int = 9,
        k_neighbors: int = 50,
        deldist: float = 1.5,
        density_quantile: float = 0.0,
        n_threads: int = 1,
        normals: np.ndarray = None,
        **kwargs,
    ) -> "PoissonMesh":
        """
        Poisson surface reconstruction.

        Parameters
        ----------
        positions : np.ndarray
            Point coordinates with shape (n, 3).
        voxel_size : float
            Sampling rate of the input point cloud.
        depth : int
            Depth of the octree used for reconstruction. Higher values
            capture finer detail but are slower.
        k_neighbors : int
            Number of neighbors for normal estimation. Ignored when
            ``normals`` is given.
        deldist : float
            Drop mesh vertices further than this distance from the
            input point cloud (in original coordinates).
        density_quantile : float
            Remove vertices with density below this quantile (0-1).
            Helps clean low-confidence regions. Set to 0 to disable.
        n_threads : int
            Number of threads for Poisson reconstruction. Set to -1
            to use all available cores.
        normals : np.ndarray, optional
            Precomputed per-point normals with shape (n, 3). When
            provided, internal normal estimation is skipped.

        Returns
        -------
        PoissonMesh
            Reconstructed surface mesh.
        """
        import open3d as o3d

        positions = np.asarray(positions, dtype=np.float64)

        pcd = o3d.geometry.PointCloud()
        pcd.points = o3d.utility.Vector3dVector(positions / voxel_size)
        if normals is None:
            pcd.estimate_normals(
                search_param=o3d.geometry.KDTreeSearchParamKNN(knn=k_neighbors)
            )
            pcd.orient_normals_consistent_tangent_plane(k=k_neighbors)
        else:
            pcd.normals = o3d.utility.Vector3dVector(
                np.asarray(normals, dtype=np.float64)
            )

        mesh, densities = o3d.geometry.TriangleMesh.create_from_point_cloud_poisson(
            pcd,
            depth=depth,
            width=0,
            scale=1.2,
            linear_fit=False,
            n_threads=n_threads,
        )

        # Remove low-density vertices
        if density_quantile > 0:
            densities = np.asarray(densities)
            threshold = np.quantile(densities, density_quantile)
            vertices_to_remove = densities < threshold
            mesh.remove_vertices_by_mask(vertices_to_remove)

        # Remove vertices far from the original point cloud
        if deldist is not None and deldist > 0:
            deldist_norm = deldist / voxel_size
            mesh_vertices = np.asarray(mesh.vertices)
            pcd_tree = o3d.geometry.KDTreeFlann(pcd)
            distances = np.empty(len(mesh_vertices))
            for i, v in enumerate(mesh_vertices):
                _, _, dist_sq = pcd_tree.search_knn_vector_3d(v, 1)
                distances[i] = dist_sq[0]
            vertices_to_remove = distances > deldist_norm**2
            mesh.remove_vertices_by_mask(vertices_to_remove)

        # Scale back to original coordinates
        mesh.vertices = o3d.utility.Vector3dVector(
            np.asarray(mesh.vertices) * voxel_size
        )

        return cls(mesh=mesh)


class AlphaShape(TriangularMesh):
    @classmethod
    def fit(
        cls,
        positions: np.ndarray,
        voxel_size: float = 1,
        alpha: float = 1,
        target_edge_length: float | None = None,
        smoothness: float = 0.0,
        curvature_weight: float = 0.0,
        pressure: float = 0.0,
        boundary_ring: int = 0,
        **kwargs,
    ) -> "AlphaShape":
        """
        Alpha shape surface reconstruction.

        Parameters
        ----------
        positions : np.ndarray
            Point coordinates with shape (n, 3).
        voxel_size : float
            Sampling rate of the input point cloud.
        alpha : float
            Alpha-shape parameter. Larger values yield coarser
            features. ``1`` produces a convex hull.
        target_edge_length : float
            Target edge length for remeshing before fairing.
            ``-1`` uses the average edge length of the mesh.
        smoothness : float
            Controls the balance between position anchoring and curvature
            minimization. 0 = vertices stay in place, 1 = full curvature
            minimization.
        curvature_weight : float
            Weight for triharmonic (higher-order smoothing) energy.
        pressure : float
            Internal mesh pressure along vertex normals.
        boundary_ring : int
            Number of vertex rings around inferred vertices to
            include in fairing.

        Returns
        -------
        AlphaShape
            Reconstructed surface mesh.
        """
        import open3d as o3d

        positions = np.asarray(positions, dtype=np.float64)

        scale = np.abs(positions).max() or 1.0
        pcd = o3d.geometry.PointCloud()
        pcd.points = o3d.utility.Vector3dVector(positions.copy() / scale)
        try:
            with o3d.utility.VerbosityContextManager(o3d.utility.VerbosityLevel.Error):
                mesh = o3d.geometry.TriangleMesh.create_from_point_cloud_alpha_shape(
                    pcd, alpha
                )
        except Exception:
            from scipy.spatial import ConvexHull as scConvexHull

            hull = scConvexHull(positions, qhull_options="Qs")
            return cls(mesh=meshing.to_open3d(positions[hull.vertices], hull.simplices))

        mesh.vertices = o3d.utility.Vector3dVector(
            np.multiply(np.asarray(mesh.vertices), scale)
        )

        mesh = mesh.remove_non_manifold_edges()
        mesh = mesh.remove_degenerate_triangles()
        mesh = mesh.remove_duplicated_triangles()
        mesh = mesh.remove_unreferenced_vertices()
        mesh = mesh.remove_duplicated_vertices()

        # Better compression and guaranteed to be watertight
        if alpha == 1:
            mesh = o3d.t.geometry.TriangleMesh.from_legacy(mesh)
            mesh = mesh.compute_convex_hull()
            mesh = mesh.to_legacy()

        if smoothness == 0 and curvature_weight == 0 and pressure == 0:
            return cls(mesh=mesh)

        mesh = meshing.remesh(mesh, target_edge_length)
        vs = np.asarray(mesh.vertices, dtype=np.float64)
        fs = np.asarray(mesh.triangles)

        distances, _ = utils.find_closest_points(positions, vs)
        edge_length = target_edge_length
        if target_edge_length is None:
            edge_length = float(np.median(meshing.compute_edge_lengths(mesh)))
        vids = np.where(distances > edge_length / 2.0)[0]

        if len(vids) == 0:
            return cls(mesh=meshing.to_open3d(vs, fs))

        vs = meshing.fair_mesh(
            vs,
            fs,
            vids,
            smoothness=smoothness,
            curvature_weight=curvature_weight,
            pressure=pressure,
            n_ring=boundary_ring,
        )
        return cls(mesh=meshing.to_open3d(vs, fs))


class ShrinkWrap(TriangularMesh):
    @classmethod
    def fit(
        cls,
        positions: np.ndarray,
        voxel_size: float = 1,
        max_iter: int = 100,
        k_neighbors: int = 8,
        target_edge_length: float | None = None,
        smoothness: float = 0.0,
        curvature_weight: float = 0.0,
        pressure: float = 0.0,
        boundary_ring: int = 0,
        tol: float = -1,
        normals: np.ndarray = None,
        bridge_gaps: bool = True,
        **kwargs,
    ) -> "ShrinkWrap":
        """
        Shrink-wrap surface reconstruction via Reach for the Spheres [1]_.

        Notes
        -----
        Starts from the convex hull of the input points and deforms it
        inward toward the point cloud under a topology-preserving,
        self-intersection-free flow. A final isotropic remeshing and
        fairing pass smooths out local artefacts left by the flow.

        The flow is sensitive to non-uniform sampling and noise in the
        input -- raw segmentation point clouds often produce sharp
        spikes where neighbouring samples disagree on the local normal.
        Best results come from inputs that are relatively clean and
        roughly equidistantly spaced, e.g. points sampled from an
        intermediate mesh reconstruction rather than the raw cloud.

        References
        ----------
        .. [1] Sellán, Batty, Stein. "Reach For the Spheres: Tangency-aware
           surface reconstruction of SDFs." SIGGRAPH Asia 2023.

        Parameters
        ----------
        positions : np.ndarray
            Point coordinates with shape (n, 3).
        voxel_size : float
            Sampling rate of the input point cloud.
        max_iter : int
            Maximum flow iterations.
        k_neighbors : int
            Neighbourhood size for normal estimation and orientation.
            Ignored when ``normals`` is given.
        target_edge_length : float
            Target edge length for the post-processing remesher, in the
            same units as ``positions``. ``-1`` uses the median edge
            length of the flowed mesh.
        smoothness : float
            Balance between position anchoring and curvature minimisation
            during fairing. 0 disables fairing.
        curvature_weight : float
            Weight for triharmonic (higher-order smoothing) energy.
        pressure : float
            Internal mesh pressure along vertex normals.
        boundary_ring : int
            Number of vertex rings around inferred vertices to include in fairing.
        tol : float
            Tangency tolerance for the flow. ``< 0`` uses the default.
        normals : np.ndarray, optional
            Precomputed per-point normals with shape (n, 3). When
            provided, internal normal estimation and the radial
            outward-flip are skipped and the supplied normals are
            trusted for the SDF sign.
        bridge_gaps : bool
            Augment the point cloud with hull-surface samples in
            regions with no nearby data, so the SDF has a coherent
            zero crossing across gaps and the mesh bridges them
            instead of diving through.

        Returns
        -------
        ShrinkWrap
            Reconstructed surface mesh.
        """
        import gpytoolbox as gpy
        import open3d as o3d
        from scipy.spatial import cKDTree

        positions = np.asarray(positions, dtype=np.float64)
        positions_orig = positions

        center = positions.mean(axis=0)
        positions = positions - center
        scale = float(np.abs(positions).max())
        positions = positions / scale

        hull_shape = AlphaShape.fit(positions, alpha=1)
        hull = hull_shape.mesh
        V0 = np.asarray(hull.vertices, dtype=np.float64)
        F0 = np.asarray(hull.triangles, dtype=np.int64)

        if normals is None:
            normals = utils.compute_normals(
                positions, k=k_neighbors, assume_single_object=True
            )
        else:
            normals = np.asarray(normals, dtype=np.float64)

        if bridge_gaps:
            hull.compute_vertex_normals()

            real_tree = cKDTree(positions)
            mean_nn = float(real_tree.query(positions, k=2)[0][:, 1].mean())
            n_hull_samples = hull_shape.points_per_sampling(mean_nn)

            o3d.utility.random.seed(0)
            pcd_hull = hull.sample_points_uniformly(number_of_points=n_hull_samples)
            hull_pts = np.asarray(pcd_hull.points, dtype=np.float64)
            hull_normals = np.asarray(pcd_hull.normals, dtype=np.float64)

            _, idx = real_tree.query(hull_pts, k=1)
            sign_hull = np.sign(
                np.einsum("ij,ij->i", hull_pts - positions[idx], normals[idx])
            )
            keep = sign_hull == -1
            positions = np.concatenate([positions, hull_pts[keep]], axis=0)
            normals = np.concatenate([normals, hull_normals[keep]], axis=0)

        tree = cKDTree(positions)

        def sdf(Q: np.ndarray):
            d, idx = tree.query(Q, k=1)
            sign = np.sign(np.einsum("ij,ij->i", Q - positions[idx], normals[idx]))
            sign = np.where(sign == 0, 1.0, sign)
            return d * sign

        V, F = gpy.reach_for_the_spheres(
            U=positions,
            sdf=sdf,
            V=V0,
            F=F0,
            max_iter=max_iter,
            tol=tol if tol > 0 else None,
        )

        mesh = meshing.to_open3d(V * scale + center, F)

        if smoothness == 0 and curvature_weight == 0 and pressure == 0:
            return cls(mesh=mesh)

        mesh = meshing.remesh(mesh, target_edge_length)
        vs = np.asarray(mesh.vertices, dtype=np.float64)
        fs = np.asarray(mesh.triangles)

        distances, _ = utils.find_closest_points(positions_orig, vs)
        if target_edge_length is None:
            edge_length = float(np.median(meshing.compute_edge_lengths(mesh)))
        vids = np.where(distances > edge_length / 2.0)[0]

        if len(vids) == 0:
            return cls(mesh=meshing.to_open3d(vs, fs))

        vs = meshing.fair_mesh(
            vs,
            fs,
            vids,
            smoothness=smoothness,
            curvature_weight=curvature_weight,
            pressure=pressure,
            n_ring=boundary_ring,
        )
        return cls(mesh=meshing.to_open3d(vs, fs))


class FlyingEdges(TriangularMesh):
    @classmethod
    def fit(
        cls,
        positions: np.ndarray,
        voxel_size: float = 1,
        smoothing_strength: float = 80.0,
        smoothing_iterations: int = 15,
        feature_angle: float = 120.0,
        **kwargs,
    ) -> "FlyingEdges":
        """
        Flying edges isosurface reconstruction.

        Parameters
        ----------
        positions : np.ndarray
            Point coordinates with shape (n, 3).
        voxel_size : float
            Sampling rate of the input point cloud. Controls the
            distance between points considered connected.
        smoothing_strength : float
            Smoothing intensity from 0 (none) to 100 (maximum).
        smoothing_iterations : int
            Number of windowed sinc smoothing iterations.
        feature_angle : float
            Edges sharper than this angle (degrees) between adjacent
            triangle normals are preserved during smoothing. 180 smooths
            everything; lower values protect more edges.

        Returns
        -------
        FlyingEdges
            Reconstructed surface mesh.
        """
        import vtk
        from vtk.util import numpy_support

        voxel_size = tuple(voxel_size for _ in range(positions.shape[1]))

        _volume, offset = utils.points_to_volume(
            positions, voxel_size, use_offset=True, out_dtype=np.uint8
        )

        # Pad volume to ensure closed edges
        pad_width = 2
        _volume = np.pad(_volume, pad_width, mode="constant", constant_values=0)
        offset = offset - pad_width

        volume = vtk.vtkImageData()
        volume.SetSpacing(voxel_size)
        volume.SetDimensions(_volume.shape)
        volume.AllocateScalars(vtk.VTK_UNSIGNED_CHAR, 1)
        _volume = numpy_support.numpy_to_vtk(_volume.ravel(order="F"), deep=False)
        volume.GetPointData().SetScalars(_volume)

        flying_edges = vtk.vtkDiscreteFlyingEdges3D()
        flying_edges.SetInputData(volume)
        flying_edges.SetValue(0, 1)
        flying_edges.ComputeNormalsOn()
        flying_edges.Update()

        # Convert 0-100 strength to VTK pass_band
        pass_band = 2.0 * 10 ** (-np.clip(smoothing_strength, 0, 100) / 25.0)

        smoother = vtk.vtkWindowedSincPolyDataFilter()
        smoother.SetNumberOfIterations(smoothing_iterations)
        smoother.SetPassBand(pass_band)
        smoother.SetFeatureAngle(feature_angle)
        smoother.BoundarySmoothingOff()
        smoother.FeatureEdgeSmoothingOff()
        smoother.NonManifoldSmoothingOn()
        smoother.NormalizeCoordinatesOn()
        smoother.SetInputConnection(flying_edges.GetOutputPort())
        smoother.Update()

        polydata = smoother.GetOutput()
        vertices_vtk = polydata.GetPoints().GetData()
        vertices = numpy_support.vtk_to_numpy(vertices_vtk)

        polys = polydata.GetPolys()
        faces = numpy_support.vtk_to_numpy(polys.GetConnectivityArray()).reshape(-1, 3)

        vertices = np.add(vertices, offset * voxel_size)
        return cls(mesh=meshing.to_open3d(vertices, faces), repair=False)


def _drop_small_pieces(mesh: "open3d.geometry.TriangleMesh"):
    """Remove connected pieces holding under 2% of the mesh's triangles."""
    clusters, cluster_n, _ = mesh.cluster_connected_triangles()
    clusters, cluster_n = np.asarray(clusters), np.asarray(cluster_n)
    mesh.remove_triangles_by_mask(cluster_n[clusters] < 0.02 * cluster_n.sum())
    return mesh.remove_unreferenced_vertices()


def _fill_by_refinement(
    vs: np.ndarray, fs: np.ndarray, filled: np.ndarray, max_hole_size: float | None
):
    """Refine the hole-filling faces of ``filled`` by Liepa triangulation.

    Returns the vertices, faces and indices of the vertices Liepa added.
    """
    nv = len(vs)
    new_vs, new_fs, _ = meshing.repair.triangulation_refine_leipa(
        vs, filled, np.arange(len(fs), len(filled)), np.sqrt(2)
    )
    repaired = meshing.to_open3d(new_vs, new_fs).remove_non_manifold_edges()
    new_fs = meshing.close_holes(new_vs, np.asarray(repaired.triangles), max_hole_size)
    return new_vs, new_fs, np.arange(nv, len(new_vs))


def _orient_closed_outward(vs: np.ndarray, fs: np.ndarray) -> np.ndarray:
    """Make winding consistent, then reverse closed pieces with negative volume."""
    fs = meshing.repair._orient_consistently(fs)
    labels = np.asarray(meshing.to_open3d(vs, fs).cluster_connected_triangles()[0])
    tri = vs[fs]
    volume = np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2]))
    edges = np.sort(
        np.concatenate([fs[:, [0, 1]], fs[:, [1, 2]], fs[:, [2, 0]]]), axis=1
    )
    _, inverse, counts = np.unique(
        edges, axis=0, return_inverse=True, return_counts=True
    )
    open_faces = (counts[inverse.ravel()] == 1).reshape(3, -1).any(axis=0)
    is_open = np.bincount(labels, weights=open_faces) > 0
    flip = (np.bincount(labels, weights=volume) < 0) & ~is_open
    out = fs.copy()
    out[flip[labels]] = out[flip[labels], ::-1]
    return out


def _sample_from_mesh(
    mesh: "open3d.geometry.TriangleMesh",
    n_samples: int,
    mesh_init_factor: int | None = None,
) -> np.ndarray:
    import open3d as o3d

    o3d.utility.random.seed(0)
    if mesh_init_factor is None:
        point_cloud = mesh.sample_points_uniformly(
            number_of_points=n_samples,
        )
    else:
        point_cloud = mesh.sample_points_poisson_disk(
            number_of_points=n_samples,
            init_factor=mesh_init_factor,
        )
    return np.asarray(point_cloud.points)


def _sample_from_chull(
    positions_xyz: np.ndarray, n_samples: int, mesh_init_factor: int | None = None
) -> np.ndarray:
    chull = AlphaShape.fit(positions_xyz, smoothness=0.0, alpha=1)
    return _sample_from_mesh(chull.mesh, n_samples, mesh_init_factor)


def _normalize(arr: np.ndarray):
    arr = np.atleast_2d(arr)
    norm = np.linalg.norm(arr, axis=1, keepdims=True)
    norm = np.where(norm > 1e-6, norm, 1)
    return np.divide(arr, norm, out=arr)


_MESH_CHORD_TOL = 5e-3
_MESH_MAX_SEG = 512
_MESH_MAX_VERTICES = 200_000


def _edge_length_from_curvature(kappa: float, tol: float = _MESH_CHORD_TOL) -> float:
    """Target triangle edge length from the sagitta bound ``L = sqrt(8*tol)/kappa``.

    Parameters
    ----------
    kappa : float
        Local curvature magnitude (1 / radius of curvature).
    tol : float
        Relative sagitta tolerance (chord error as a fraction of the local
        radius of curvature).

    Returns
    -------
    float
        Edge length. For near-zero curvature a large finite value is returned.
    """
    kappa = max(abs(float(kappa)), 1e-8)
    return float(np.sqrt(8.0 * tol) / kappa)


def _n_segments(extent: float, edge_length: float, min_seg: int) -> int:
    """Number of segments spanning ``extent`` at ``edge_length``, clamped.

    Parameters
    ----------
    extent : float
        Length of the axis to subdivide.
    edge_length : float
        Target edge length.
    min_seg : int
        Lower clamp on the segment count.

    Returns
    -------
    int
        Segment count in ``[min_seg, _MESH_MAX_SEG]``.
    """
    n = int(np.ceil(float(extent) / edge_length))
    return int(np.clip(n, min_seg, _MESH_MAX_SEG))


def _grid_faces(rows: int, cols: int) -> np.ndarray:
    """Triangle connectivity for a row-major ``rows x cols`` vertex grid.

    Parameters
    ----------
    rows : int
        Number of grid rows.
    cols : int
        Number of grid columns.

    Returns
    -------
    np.ndarray
        Integer triangle indices with shape (2*(rows-1)*(cols-1), 3).
    """
    r = np.arange(rows - 1)[:, None]
    c = np.arange(cols - 1)[None, :]
    v00 = (r * cols + c).ravel()
    v01 = v00 + 1
    v10 = v00 + cols
    v11 = v10 + 1
    tri_a = np.column_stack([v00, v10, v11])
    tri_b = np.column_stack([v00, v11, v01])
    return np.vstack([tri_a, tri_b]).astype(np.int32)


def merge(models: tuple[Parametrization]) -> Parametrization:
    # Right now this only really makes sense for meshes
    if not len(models):
        return None

    if all(isinstance(x, TriangularMesh) for x in models):
        has_normals = all(x.mesh.has_vertex_normals() for x in models)
        vertices, faces, normals = meshing.merge_meshes(
            vertices=[x.vertices for x in models],
            faces=[x.triangles for x in models],
            normals=(
                [np.asarray(x.mesh.vertex_normals) for x in models]
                if has_normals
                else None
            ),
        )
        return TriangularMesh(
            meshing.to_open3d(vertices, faces, normals=normals), repair=False
        )
    warnings.warn("Currently only mesh merging is supported.")
    return models[0]


# Aliases for unpickling old sessions
ConvexHull = AlphaShape
FairHull = AlphaShape
ClusteredBallPivotingMesh = BallPivoting
MarchingCubes = FlyingEdges


PARAMETRIZATION_TYPE = {
    "sphere": Sphere,
    "ellipsoid": Ellipsoid,
    "cylinder": Cylinder,
    "ball_pivoting": BallPivoting,
    "poisson": PoissonMesh,
    "rbf": RBF,
    "alpha_shape": AlphaShape,
    "shrink_wrap": ShrinkWrap,
    "spline": SplineCurve,
    "flying_edges": FlyingEdges,
}
