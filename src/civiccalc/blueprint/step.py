# SPDX-License-Identifier: Apache-2.0
"""Read the subset of STEP geometry used by a building space, on demand."""

import re
from collections import defaultdict
from functools import lru_cache

import numpy as np
from shapely.geometry import Polygon
from shapely.ops import unary_union

ENTITY = re.compile(rb"(?m)^\s*#(\d+)\s*=\s*(IFC\w+)\s*\(")
TOKENS = re.compile(r"'(?:''|[^'])*'|[(),]|[^,\s()']+")


class Link(int):
    """A STEP reference, distinguishable from a scalar."""


def decode(body):
    stack = [[]]
    for t in TOKENS.findall(body):
        if t == ",":
            continue
        if t == "(":
            stack.append([])
            continue
        if t == ")":
            if len(stack) == 1:
                raise ValueError("extra parenthesis")
            v = stack.pop()
            if (
                stack[-1]
                and isinstance(stack[-1][-1], str)
                and stack[-1][-1].startswith("IFC")
                and len(v) == 1
            ):
                stack[-1].pop()
                v = v[0]
        elif t.startswith("#"):
            v = Link(t[1:])
        elif t in ("*", "$"):
            v = None
        elif t.startswith("'"):
            v = re.sub(
                r"\\X2\\([\da-f]+)\\X0\\",
                lambda x: bytes.fromhex(x[1]).decode("utf-16-be", "replace"),
                t[1:-1].replace("''", "'"),
                flags=re.I,
            )
        elif t.startswith(".") and t.endswith("."):
            v = t[1:-1]
        else:
            try:
                v = float(t)
            except ValueError:
                v = t
        stack[-1].append(v)
        if len(stack) > 128:
            raise ValueError("nesting")
    if len(stack) != 1:
        raise ValueError("open list")
    return stack[0]


class File:
    def __init__(self, path):
        if path.stat().st_size > 300_000_000:
            raise ValueError("oversize STEP file")
        self.buffer = path.read_bytes()
        self.labels = defaultdict(list)
        self.index = {}
        for m in ENTITY.finditer(self.buffer):
            i = Link(m[1])
            k = m[2].decode().upper()[3:]
            self.index[i] = (k, m.end())
            self.labels[k].append(i)
        self.parsed = {}
        self.scale = {}
        self.units = []
        for unit in self.labels["UNITASSIGNMENT"]:
            for ref in self[unit][0]:
                if self.type(ref) != "SIUNIT":
                    continue
                _, dimension, prefix, word = self[ref][:4]
                if dimension not in ["LENGTHUNIT", "AREAUNIT", "VOLUMEUNIT"]:
                    continue
                self.units.append((ref, dimension, ((prefix or "") + word).lower()))
                exponent = {"SQUARE_METRE": 2, "CUBIC_METRE": 3, "METRE": 1}.get(word)
                factor = {
                    None: 1,
                    "MICRO": 1e-6,
                    "MILLI": 0.001,
                    "CENTI": 0.01,
                    "DECI": 0.1,
                    "KILO": 1e3,
                }.get(prefix)
                if exponent and factor:
                    self.scale[dimension] = factor**exponent

    def type(self, i):
        return self.index.get(i, ("", 0))[0] if isinstance(i, Link) else ""

    def __getitem__(self, i):
        if i not in self.parsed:
            start = self.index[i][1]
            end = self.buffer.find(b");", start)
            if end < start or end - start > 2_000_000:
                raise ValueError("bad STEP record")
            self.parsed[i] = decode(self.buffer[start:end].decode("utf-8", "replace"))
        return self.parsed[i]

    def label(self, i):
        return str(self[i][2] or f"#{i}")

    def transform(self, i, depth=0):
        if depth > 50:
            raise ValueError("placement cycle")
        m = np.eye(4)
        if not i:
            return m
        args = self[i]
        if self.type(i) == "LOCALPLACEMENT":
            return self.transform(args[0], depth + 1) @ self.transform(
                args[1], depth + 1
            )
        origin = self[args[0]][0]
        m[: len(origin), 3] = origin

        def vec(k, default):
            if not k:
                return np.array(default)
            a = self[k][0]
            return np.array(a + ([0.0] if len(a) == 2 else []))

        if len(origin) == 3:
            z = vec(args[1], [0.0, 0.0, 1.0])
            x = vec(args[2], [1.0, 0.0, 0.0])
        else:
            z = np.array([0.0, 0.0, 1.0])
            x = vec(args[1], [1.0, 0.0, 0.0])
        z = z / np.linalg.norm(z)
        y = np.cross(z, x)
        y /= np.linalg.norm(y)
        m[:3, :3] = np.stack([np.cross(y, z), y, z], axis=1)
        return m

    def geometry(self, i):
        """Projected union of faces in the Body representation and placed vertical extent."""
        scale = self.scale.get("LENGTHUNIT")
        if not scale:
            return
        matrix = self.transform(self[i][5])
        patches = []
        zs = []
        origins = []

        def face(coords, m, voids=()):
            def xy(vertices):
                mapped = (
                    np.array([list(v) + [0] * (3 - len(v)) + [1] for v in vertices])
                    @ m.T
                )
                zs.extend(mapped[:, 2] * scale)
                return mapped[:, :2] * scale

            if len(coords) < 3:
                return
            p = Polygon(xy(coords), [xy(r) for r in voids])
            if not p.is_valid:
                p = p.buffer(0)
            if p.area > 1e-12:
                patches.append(p)

        def ring(n):
            if self.type(n) == "INDEXEDPOLYCURVE":
                if self[n][1]:
                    raise ValueError("segmented polycurve")
                return self[self[n][0]][0]
            if self.type(n) not in ("POLYLINE", "POLYLOOP"):
                raise ValueError("unsupported curve")
            return [self[p][0] for p in self[n][0]]

        def walk(n, m, depth):
            if depth > 18:
                raise ValueError("recursive solid")
            a = self[n]
            kind = self.type(n)
            if kind == "EXTRUDEDAREASOLID":
                base = m @ self.transform(a[1])
                prof = self[a[0]]
                holes = []
                if self.type(a[0]) == "RECTANGLEPROFILEDEF":
                    x, y = prof[3] / 2, prof[4] / 2
                    coords = [[-x, -y], [-x, y], [x, y], [x, -y]]
                    base = base @ self.transform(prof[2])
                else:
                    coords = ring(prof[2])
                    if self.type(a[0]) == "ARBITRARYPROFILEDEFWITHVOIDS":
                        holes = [ring(h) for h in prof[3]]
                delta = (
                    m[:3, :3] @ self.transform(a[1])[:3, :3] @ np.array(self[a[2]][0])
                )
                delta = delta * a[3] / np.linalg.norm(delta)
                if np.linalg.norm(delta[:2]) > 1e-6:
                    raise ValueError("skew solid")
                face(coords, base, holes)
                top = base.copy()
                top[:3, 3] += delta
                face(coords, top, holes)
            elif kind in ("FACETEDBREP", "MANIFOLDSOLIDBREP"):
                walk(a[0], m, depth + 1)
            elif kind in (
                "CLOSEDSHELL",
                "OPENSHELL",
                "CONNECTEDFACESET",
                "SHELLBASEDSURFACEMODEL",
                "FACEBASEDSURFACEMODEL",
            ):
                for child in a[0]:
                    walk(child, m, depth + 1)
            elif kind == "FACE":
                loops = [
                    ring(self[b][0])
                    for b in sorted(
                        a[0], key=lambda b: self.type(b) != "FACEOUTERBOUND"
                    )
                ]
                face(loops[0], m, loops[1:])
            elif kind in ("POLYGONALFACESET", "TRIANGULATEDFACESET"):
                cloud = self[a[0]][0]
                for j in a[2] if kind == "POLYGONALFACESET" else a[3]:
                    indices = self[j][0] if isinstance(j, Link) else j
                    face([cloud[int(k) - 1] for k in indices], m)
            elif kind == "MAPPEDITEM":
                origin, rep = self[a[0]][:2]
                params = self[a[1]]
                transform = np.eye(4)
                transform[:3, 3] = self[params[2]][0]
                for col, idx in enumerate([0, 1, 4]):
                    if idx < len(params) and params[idx]:
                        transform[:3, col] = self[params[idx]][0]
                transform[:3, :3] *= params[3] or 1.0
                for part in self[rep][3]:
                    walk(
                        part,
                        m @ transform @ np.linalg.inv(self.transform(origin)),
                        depth + 1,
                    )
            else:
                raise ValueError("unsupported solid")

        shape = self[i][6]
        if not shape:
            return
        for rep in self[shape][2]:
            if str(self[rep][1]).lower() != "body":
                continue
            for solid in self[rep][3]:
                origins.append(solid)
                walk(solid, matrix, 0)
        if patches:
            return unary_union(patches), min(zs), max(zs), origins


@lru_cache(2)
def load(path, mtime):
    return File(path)
