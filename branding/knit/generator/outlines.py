"""Analytic outlines for the stuffed Tube profile (XY plane).

The outer superellipse is the original V10 formula. The inner triangle
uses tangent circular fillets rather than sampled foreground pixels.
"""
import math


def tube_boundaries(outline, samples=512):
    outer = outline["outer"]
    hole = outline["hole"]
    a, b, power = (outer[k] for k in ("a", "b", "power"))
    left, tip, height, radius = (hole[k] for k in ("left", "tip", "half_height", "fillet"))
    assert a > 0 and b > 0 and power > 2
    assert left < 0 < tip and height > 0 and radius > 0

    # The rounded triangle is the Minkowski sum of an inset triangle
    # and a disk. The original three straight sides remain tangent.
    slope = height / (tip-left)
    inset_tip = tip - radius * math.hypot(1, slope) / slope
    inset_left = left + radius
    inset_height = slope * (inset_tip-inset_left)
    assert inset_left < 0 < inset_tip and inset_height > 0
    vertices = ((inset_left, -inset_height), (inset_tip, 0.0),
                (inset_left, inset_height))
    edges = tuple(zip(vertices, vertices[1:]+vertices[:1]))

    def distance_squared(x, y):
        inside = True
        nearest = math.inf
        for (px,py),(qx,qy) in edges:
            dx,dy = qx-px,qy-py
            ux,uy = x-px,y-py
            inside &= dx*uy-dy*ux >= 0
            t = max(0., min(1., (ux*dx+uy*dy)/(dx*dx+dy*dy)))
            nearest = min(nearest, (ux-t*dx)**2+(uy-t*dy)**2)
        return 0. if inside else nearest

    inner_ring, outer_ring = [], []
    for i in range(samples):
        # Preserve the existing clockwise topology and UV convention.
        theta = -math.tau*i/samples
        x,y = math.cos(theta),math.sin(theta)
        ro = ((abs(x)/a)**power+(abs(y)/b)**power)**(-1/power)
        lo,hi = 0.,ro
        assert distance_squared(hi*x,hi*y)>radius**2
        for _ in range(44):
            mid=(lo+hi)*.5
            if distance_squared(mid*x,mid*y)<=radius**2:
                lo=mid
            else:
                hi=mid
        ri=(lo+hi)*.5
        inner_ring.append((ri*x,ri*y))
        outer_ring.append((ro*x,ro*y))
    return inner_ring, outer_ring
