"""Compute a 90 m topographic factor with the existing disk D8 engine."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import subprocess
import shutil
from tempfile import TemporaryDirectory

import numpy as np
from filelock import FileLock
from pyproj import Transformer
import rasterio as rio
from rasterio.features import geometry_mask
from rasterio.transform import array_bounds, from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import Resampling, reproject, transform_bounds
from rasterio.windows import Window, from_bounds, transform as window_transform
from shapely.geometry import box, mapping
from shapely.ops import transform as project, unary_union

from .historical import sha256
from .hydrology import upstream_ids
from .study_factors import save_json
from .study_flow import basin_plan, get_tile, tile_names, NODATA, NO_INDEX

METRIC = "+proj=lcc +lat_1=9 +lat_2=24 +lat_0=16 +lon_0=2 +datum=WGS84 +units=m +no_defs"
STEP = 90
BLOCK = 1200
VERSION = "ls90-lcc-horn-v1"


def ls_factor(flow, slope):
    """Guide expression. Input slope is a degree value on the routing grid."""
    valid = np.isfinite(flow) & (flow >= 0) & np.isfinite(slope) & (slope >= 0) & (slope <= 90)
    with np.errstate(invalid="ignore"):
        return np.where(valid, 1.4 * (flow * (90 / 22.1)) ** .4 *
                        (np.sin(slope * .01745) / .09) ** 1.4, np.nan)


def horn(values, row, col):
    """Evaluate Horn at target cells from the unfilled metric DEM."""
    a, b, c = (values[row - 1, col + offset] for offset in (-1, 0, 1))
    d, e, f = (values[row, col + offset] for offset in (-1, 0, 1))
    g, h, i = (values[row + 1, col + offset] for offset in (-1, 0, 1))
    dx = (c + 2*f + i - a - 2*d - g) / (8 * STEP)
    dy = (g + 2*h + i - a - 2*b - c) / (8 * STEP)
    return np.where(np.isfinite(e), np.degrees(np.arctan(np.hypot(dx, dy))), np.nan)


def supplement(data, missing, affine, tile_files, touched, *, online=False):
    for path, envelope in tile_files:
        fractional = from_bounds(*envelope, transform=affine)
        x0, y0 = max(0, math.floor(fractional.col_off)), max(0, math.floor(fractional.row_off))
        x1 = min(data.shape[1], math.ceil(fractional.col_off + fractional.width))
        y1 = min(data.shape[0], math.ceil(fractional.row_off + fractional.height))
        if x0 >= x1 or y0 >= y1:
            continue
        selection = np.s_[y0:y1, x0:x1]
        mask = missing[selection]
        if not mask.any():
            continue
        local = window_transform(Window(x0, y0, x1-x0, y1-y0), affine)
        extra = np.full(mask.shape, np.nan, dtype="float32")
        if not path.is_file():
            if not online:
                continue
            path = get_tile(path.parent, path.stem)
        with rio.open(path) as src:
            reproject(rio.band(src, 1), extra, dst_crs=METRIC, dst_transform=local,
                      dst_nodata=np.nan, resampling=Resampling.average)
        take = mask & np.isfinite(extra)
        data[selection][take] = extra[take]
        mask[take] = False
        touched[path.name] += int(take.sum())


def compute(seed, geometry, positions, grid, dem, cache, scratch, engine, *, online=False):
    project_m = Transformer.from_crs(4326, METRIC, always_xy=True)
    domain = project(project_m.transform, geometry)
    x0, y0, x1, y1 = domain.bounds
    left, top = (math.floor(x0/STEP)-2)*STEP, (math.ceil(y1/STEP)+2)*STEP
    width, height = math.ceil((x1-left)/STEP)+2, math.ceil((top-y0)/STEP)+2
    if width * height >= NO_INDEX:
        raise ValueError(f"Domaine {seed} trop grand pour l’index 32 bits du moteur D8.")
    if width * height * 15 > shutil.disk_usage(scratch).free:
        raise ValueError(f"Espace disque insuffisant pour le domaine amont {seed}.")
    affine = from_origin(left, top, STEP, STEP)
    rr, cc = np.unravel_index(positions, (grid["height"], grid["width"]))
    x, y = grid["transform"] * (cc + .5, rr + .5)
    tx, ty = Transformer.from_crs(grid["crs"], METRIC, always_xy=True).transform(x, y)
    nc, nr = np.floor((~affine) * (tx, ty)).astype("int64")
    order = np.argsort((nr // BLOCK) * math.ceil(width/BLOCK) + nc // BLOCK, kind="stable")
    blocks = (nr[order] // BLOCK) * math.ceil(width/BLOCK) + nc[order] // BLOCK
    block_targets = dict(zip(np.unique(blocks), np.split(order, np.flatnonzero(np.diff(blocks)) + 1), strict=True))
    tiles = []
    for lat, lon, name in tile_names(geometry.buffer(.003)):
        path = cache / f"{name}.hgt"
        if path.is_file() or online:
            tiles.append((path, transform_bounds(4326, METRIC, lon-.001, lat-.001, lon+1.001, lat+1.001)))
    slopes = np.full(len(positions), np.nan, dtype="float32")
    touched = Counter()
    count = missing_count = 0
    print(f"LS90 {seed}: {width:,} × {height:,}, {len(positions):,} cibles", flush=True)
    with TemporaryDirectory(dir=scratch) as temp:
        folder = Path(temp)
        raw = np.memmap(folder/"elevation.i16", dtype="<i2", mode="w+", shape=(height,width))
        with WarpedVRT(dem, crs=METRIC, transform=affine, width=width, height=height,
                       resampling=Resampling.average, dtype="float32", nodata=np.nan,
                       warp_mem_limit=96) as vrt:
            for row in range(0,height,BLOCK):
                for col in range(0,width,BLOCK):
                    w,h = min(BLOCK,width-col), min(BLOCK,height-row)
                    sub = Window(col,row,w,h)
                    trans = window_transform(sub,affine)
                    outline = box(*array_bounds(h,w,trans))
                    piece = domain.intersection(outline)
                    index = (row//BLOCK) * math.ceil(width/BLOCK) + col//BLOCK
                    ids = block_targets.get(index,np.empty(0,dtype=int))
                    raw[sub.toslices()] = NODATA
                    if piece.is_empty or piece.area == 0:
                        continue
                    inside = geometry_mask([mapping(piece)],(h,w),trans,invert=True)
                    if not inside.any():
                        continue
                    # The domain window has an external two-cell margin.
                    left_h, top_h = max(0,col-1), max(0,row-1)
                    right_h,bottom_h = min(width,col+w+1),min(height,row+h+1)
                    halo = Window(left_h,top_h,right_h-left_h,bottom_h-top_h)
                    elevations = vrt.read(1,window=halo)
                    ys,xs = row-top_h,col-left_h
                    center = np.s_[ys:ys+h,xs:xs+w]
                    needed = np.zeros(elevations.shape,dtype=bool)
                    needed[center]=inside
                    if ids.size:
                        r,c=nr[ids]-top_h,nc[ids]-left_h
                        for dy in (-1,0,1):
                            for dx in (-1,0,1):
                                needed[r+dy,c+dx]=True
                    missing = needed & ~np.isfinite(elevations)
                    if missing.any():
                        supplement(elevations,missing,window_transform(halo,affine),tiles,touched,online=online)
                    if ids.size:
                        slopes[ids]=horn(elevations,r,c)
                    data=elevations[center]
                    finite=inside & np.isfinite(data)
                    count+=int(finite.sum())
                    missing_count+=int((inside & ~finite).sum())
                    raw_view=raw[sub.toslices()]
                    raw_view[finite]=np.rint(data[finite]).astype("<i2")
                    del raw_view
                if height > 7000:
                    print(f"  MNT 90 m {min(row+BLOCK,height):,}/{height:,} lignes",flush=True)
        raw.flush()
        del raw
        if missing_count:
            raise ValueError(f"Bassin {seed}: {missing_count} pixels 90 m sans MNT, routage interrompu.")
        indices=np.where((nr>=0)&(nr<height)&(nc>=0)&(nc<width),nr*width+nc,NO_INDEX)
        indices.astype("<u4").tofile(folder/"targets.i32")
        run=subprocess.run([str(engine.resolve()),str(folder.resolve()),str(width),str(height)],
                           capture_output=True,text=True,check=True)
        balance=run.stdout.strip()
        if balance != f"valid={count} routed={count}":
            raise ValueError(f"Bilan inattendu pour {seed}: {balance}")
        sampled=np.fromfile(folder/"sampled.i32",dtype="<u4")
    if sampled.size != positions.size:
        raise ValueError("Nombre de cibles LS inattendu.")
    flow=np.where(sampled==NO_INDEX,np.nan,sampled.astype("float64"))
    ls=ls_factor(flow,slopes)
    result=dict(seed=int(seed),window=[width,height],routed_pixels=count,targets=int(positions.size),
                flow_valid=int(np.isfinite(flow).sum()),ls_valid=int(np.isfinite(ls).sum()),
                dem_gaps=missing_count,tile_fill=dict(sorted(touched.items())),balance=balance)
    print("  ",result["balance"],f"LS {result['ls_valid']}/{result['targets']}",flush=True)
    return flow,slopes,ls,result


def route90(study, dem_path, basins, cache, scratch, engine, baseline, output, limit=None):
    grid, zone, owner, roots, _, downstream, shapes = basin_plan(study,basins)
    expected=json.loads((baseline/"manifest-d8.json").read_bytes())
    sources={k:sha256(path) for k,path in (("study_sha256",study),("dem_sha256",dem_path),
                                         ("basins_sha256",basins),("engine_sha256",engine))}
    if any(expected[key]!=value for key,value in sources.items()):
        raise ValueError("Les intrants vérifiés du D8 natif ont changé.")
    request=dict(sources,version=VERSION,crs=METRIC,resolution_m=STEP)
    output.mkdir(parents=True,exist_ok=True)
    scratch.mkdir(parents=True,exist_ok=True)
    config=output/"request.json"
    if config.exists() and json.loads(config.read_bytes())!=request:
        raise ValueError("Paramètres différents des points de reprise LS.")
    save_json(config,request)
    def members(seed):
        return upstream_ids(downstream,[seed])
    ordered=sorted(roots,key=lambda seed:len(members(seed)))
    fields={key:np.full(zone.shape,np.nan,dtype="float32") for key in ("flow90","slope90","ls")}
    records=[]
    assigned=np.zeros(zone.size,dtype=bool)
    with rio.open(dem_path) as dem:
        for seed in ordered[:limit]:
            selected=members(seed)
            positions=np.flatnonzero(np.isin(owner.ravel(),list(selected)))
            path=output/f"{seed}.npz"
            detail=path.with_suffix(".json")
            if path.is_file() and detail.is_file():
                with np.load(path) as saved:
                    np.testing.assert_array_equal(saved["positions"],positions)
                    arrays=[saved[key] for key in fields]
                record=json.loads(detail.read_bytes())
                print(f"LS90 {seed}: reprise vérifiée",flush=True)
            else:
                geometry=unary_union([shapes[k] for k in sorted(selected)])
                *arrays,record=compute(seed,geometry,positions,grid,dem,cache,scratch,engine)
                with path.with_suffix(".partial").open("wb") as stream:
                    np.savez_compressed(stream,positions=positions,**dict(zip(fields,arrays,strict=True)))
                path.with_suffix(".partial").replace(path)
                save_json(detail,record)
            if assigned[positions].any():
                raise ValueError("Domaines LS attribués plusieurs fois.")
            assigned[positions]=True
            records.append(record)
            for key,values in zip(fields,arrays,strict=True):
                fields[key].ravel()[positions]=values
    if limit is not None:
        return
    if not np.array_equal(assigned,zone.ravel()):
        raise ValueError("Le plan amont ne couvre pas la grille d’étude.")
    for key,values in fields.items():
        temporary=output/f"{key}.partial.tif"
        with rio.open(temporary,"w",driver="GTiff",count=1,dtype="float32",nodata=np.nan,
                      compress="deflate",**grid) as dst:
            dst.write(values,1)
            dst.update_tags(method=VERSION,source_resolution_m=str(STEP),unit={
                "ls":"1","flow90":"cellules contributrices de 90 m","slope90":"degrés"}[key])
        temporary.replace(output/f"{key}.tif")
    tile_provenance={}
    for name in sorted({name for record in records for name in record["tile_fill"]}):
        path=cache/name
        source=json.loads(path.with_suffix(".json").read_bytes())
        if sha256(path)!=source["sha256"]:
            raise ValueError(f"Empreinte du MNT complémentaire différente : {name}")
        tile_provenance[name]=source
    save_json(output/"manifest-ls90.json",dict(request,domains=records,zone_cells=int(zone.sum()),
              tile_provenance=tile_provenance,
              valid={key:int(np.isfinite(values).sum()) for key,values in fields.items()},
              formula="1.4 * (Fac * 90 / 22.1)^0.4 * (sin(slope_deg * 0.01745) / 0.09)^1.4"))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for option in ("study","dem","basins","cache","scratch","engine","baseline","output"):
        parser.add_argument(f"--{option}",type=Path,required=True)
    parser.add_argument("--limit",type=int)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    with FileLock(str(args.output/"route90.lock"),timeout=0):
        route90(args.study,args.dem,args.basins,args.cache,args.scratch,args.engine,args.baseline,args.output,args.limit)


if __name__=="__main__":
    main()

