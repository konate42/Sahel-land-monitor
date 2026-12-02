import numpy as np
from pyproj import Geod
from rasterio.features import rasterize
from rasterio.windows import Window, transform as window_transform
from shapely.geometry import box, mapping
def cell_areas(aoi, transform, width, height, progress=lambda *args: None):
    """Same geodesic cell intersections as pilot, optimized for interior cells."""
    areas = np.zeros((height, width), dtype='float64')
    geod = Geod(ellps='WGS84')
    for offset in range(0, height, 128):
        win = Window(0, offset, width, min(128, height-offset))
        t = window_transform(win, transform)
        dims = (int(win.height), width)
        inside = rasterize([(mapping(aoi), 1)], out_shape=dims, transform=t, dtype='uint8')
        boundary = rasterize([(mapping(aoi.boundary), 1)], out_shape=dims, transform=t,
                             all_touched=True, dtype='uint8')
        local = np.zeros(dims, dtype='float64')
        for row in range(dims[0]):
            x, y = t*(0, row)
            full = abs(geod.geometry_area_perimeter(box(x, y+t.e, x+t.a, y))[0])/1e6
            local[row] = inside[row]*full
        for row, col in zip(*np.where(boundary)):
            x, y = t*(int(col), int(row))
            part = aoi.intersection(box(x, y+t.e, x+t.a, y))
            local[row, col] = abs(geod.geometry_area_perimeter(part)[0])/1e6 if not part.is_empty else 0
        areas[offset:offset+dims[0]] = local
        progress(80+int(8*(offset+dims[0])/height), 'Superficies RF par intersection géodésique')
    return areas

