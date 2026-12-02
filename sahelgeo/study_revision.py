"""Build the revised 2025 factors and RF from the verified study products."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import shutil

from joblib import dump
import numpy as np
import rasterio as rio
from rasterio.features import geometry_mask
from rasterio.vrt import WarpedVRT
from rasterio.warp import Resampling, transform_geom
from rasterio.windows import Window, transform as window_transform
from scipy.spatial import cKDTree
from sklearn.ensemble import RandomForestClassifier
from sklearn.model_selection import StratifiedGroupKFold

from . import annual_raw
from .experimental_map import create_map
from .harmonize import BUFFER_M, DJIBO, write_csv
from .historical import sha256
from .hybrid_class1 import projected, read_csv, scores
from .recipes import CLASSES, REVISED_STUDY_FEATURES as FEATURES, REVISED_STUDY_RECIPE as RECIPE
from .study_factors import save_json
from .study_outputs import package
from .topography90 import ls_factor

LULC = {1:"Forêt", 2:"Agriculture", 3:"Savane et pâturages", 4:"Végétation éparse", 5:"Sols nus"}
GUIDE_LULC = {1:[110,40,60], 2:[14,20,30], 3:[120,130,140], 4:[150], 5:[190,200]}
AWC_MM = np.array([150,125,100,75,50,15,0], dtype="float32")
AWC_CLASS = np.array([1,1,1,2,2,3,3], dtype="uint8")
CATEGORICAL = {"lulc", "Awc", "texture"}


def reclassify_awc(source):
    valid = np.isin(source, np.arange(1,8))
    mm = np.full(source.shape,np.nan,dtype="float32")
    classes = np.zeros(source.shape,dtype="uint8")
    ix = source[valid].astype(int)-1
    mm[valid],classes[valid]=AWC_MM[ix],AWC_CLASS[ix]
    return mm,classes


def ordered_classes(values, cuts):
    valid = np.isfinite(values)
    result = np.zeros(values.shape,dtype="uint8")
    result[valid] = 1 + np.searchsorted(cuts,values[valid],side="left")
    return result


def aligned_cover(cover, grid, zone):
    with rio.open(cover) as source, WarpedVRT(source, **grid, resampling=Resampling.nearest,
                                              dtype="float32", nodata=np.nan) as vrt:
        strata = vrt.read(1)
    if np.any(zone & np.isfinite(strata) & ~np.isin(strata, [0, *LULC])):
        raise ValueError("Code hors légende dans l’archive LULC.")
    return np.where(zone & np.isin(strata, list(LULC)), strata, np.nan)


def write_layer(path, data, profile, unit, *, nodata=np.nan, year=2025):
    with rio.open(path,"w",**{**profile,"count":1,"dtype":str(data.dtype),"nodata":nodata}) as dst:
        dst.write(data,1)
        dst.update_tags(recipe=RECIPE, unit=unit, analysis_year=str(year))


def study_layers(baseline, hydro, cover, cover_evidence, output):
    manifest = json.loads((baseline/"manifest.json").read_bytes())
    hydro_manifest = json.loads((hydro/"manifest-ls90.json").read_bytes())
    if hydro_manifest["study_sha256"] != manifest["study_sha256"] or hydro_manifest["resolution_m"] != 90:
        raise ValueError("Le LS90 ne correspond pas à la zone d’étude originale.")
    if sha256(cover) != cover_evidence["archive_sha256"]:
        raise ValueError("L’archive d’occupation du sol diffère de la source contrôlée.")
    with rio.open(baseline/"ndvi.tif") as template:
        profile = template.profile
        grid = dict(crs=template.crs,transform=template.transform,width=template.width,height=template.height)
        zone = geometry_mask([transform_geom("EPSG:4326",template.crs,manifest["study_area"])],
                             template.shape,template.transform,invert=True)

    def load(path):
        with rio.open(path) as ds:
            if ds.count!=1 or any(getattr(ds,key)!=value for key,value in grid.items()):
                raise ValueError(f"Grille inattendue : {path.name}")
            return ds.read(1,masked=True).astype("float32").filled(np.nan)

    strata = aligned_cover(cover, grid, zone)
    awc,awc_classes = reclassify_awc(load(baseline/"awc.tif"))
    ls = load(hydro/"ls.tif")
    slope90,flow90 = [load(hydro/f"{name}.tif") for name in ("slope90","flow90")]
    np.testing.assert_allclose(ls,ls_factor(flow90.astype(float),slope90),rtol=3e-7,atol=2e-6,equal_nan=True)
    if int(np.isfinite(ls).sum()) != hydro_manifest["valid"]["ls"]:
        raise ValueError("Le masque du LS diffère du calcul publié.")
    revised = {"lulc":strata,"awc":np.where(awc_classes>0,awc_classes,np.nan).astype("float32"),"ls":ls}
    units = {"lulc":"strates AGRHYMET CILSS 1–5","awc":"classe de réserve 1 élevée, 2 moyenne, 3 faible","ls":"1"}
    originals = {"lulc":"lulc.tif","awc":"awc.tif","ls":"flow.tif"}
    comparison = {}
    factors, arrays = {}, []
    for key in FEATURES:
        name=key.lower()
        if name in revised:
            data=revised[name]
            write_layer(output/f"{name}.tif",data,profile,units[name])
            old=load(baseline/originals[name])
            comparison[name]={"former":originals[name],"new":f"{name}.tif",
                              "old_valid":int(np.isfinite(old).sum()),"new_valid":int(np.isfinite(data).sum()),
                              "comparable_values":False}
            if name in ("lulc","awc"):
                pairs=np.stack((old[zone],data[zone]),axis=1)
                pairs=np.where(np.isfinite(pairs),pairs,0).astype(int)
                comparison[name]["code_pairs_0_nodata"]={f"{x}:{y}":int(count) for (x,y),count in sorted(Counter(map(tuple,pairs)).items())}
            info={"unit":units[name],"valid_cells":int(np.isfinite(data).sum()),
                  "min_max":[float(np.nanmin(data)),float(np.nanmax(data))]}
        else:
            path=baseline/f"{name}.tif"
            data=load(path)
            shutil.copyfile(path,output/path.name)
            info=manifest["factors"][name]
            comparison[name]={"former":path.name,"new":path.name,"byte_identical":True,
                              "sha256":sha256(path),"old_valid":info["valid_cells"],"new_valid":info["valid_cells"]}
        if (np.isfinite(data) & ~zone).any():
            raise ValueError(f"Valeur hors du masque dans {name}.")
        arrays.append(data)
        factors[name]=info

    old_ndvi=load(baseline/"classes-ndvi.tif")
    vegetation=np.where(np.isfinite(strata)&np.isin(old_ndvi,range(1,6)),strata+old_ndvi,np.nan)
    products={
        "classes-lulc":(np.nan_to_num(strata).astype("uint8"),units["lulc"],0),
        "classes-awc":(awc_classes,units["awc"],0),
        "awc-capacite-nominale":(awc,"valeur nominale HWSD, mm/m ou mm selon REF_DEPTH",np.nan),
        "indice-vegetation":(vegetation.astype("float32"),"somme des classes NDVI et LULC",np.nan),
        "classes-vegetation":(ordered_classes(vegetation,[2,4,6,8]),"classes de vulnérabilité 1–5",0),
        "classes-ls":(ordered_classes(ls,[2,3,5,9]),"classes de susceptibilité 1–5, transfert Togo",0),
    }
    for key,(data,unit,nodata) in products.items():
        write_layer(output/f"{key}.tif",data,profile,unit,nodata=nodata)
    retained=("flow.tif","manifest-d8.json","classes-ndvi.tif","classes-cumul.tif","classes-inten.tif",
              "classes-pop.tif","classes-chep.tif","classes-granulo.tif","classes-texture.tif",
              "classes-slope.tif","indice-fse.tif","indice-re.tif","limite-originale.geojson")
    for name in retained:
        shutil.copyfile(baseline/name,output/name)
    for name in ("flow90.tif","slope90.tif","manifest-ls90.json"):
        shutil.copyfile(hydro/name,output/name)

    arrays=np.stack(arrays)
    complete=np.isfinite(arrays).all(axis=0)
    if not complete.any():
        raise ValueError("La pile révisée ne contient aucune cellule complète.")
    with rio.open(output/"predictors.tif","w",**{**profile,"count":len(FEATURES)}) as stack:
        stack.update_tags(recipe=RECIPE,analysis_year="2025",ndvi_period=manifest["ndvi_period"],
                          study_sha256=manifest["study_sha256"],complete_cells=str(complete.sum()))
        for i,name in enumerate(FEATURES,1):
            stack.write(np.where(complete,arrays[i-1],np.nan),i)
            stack.set_band_description(i,name)
            stack.update_tags(i,unit=factors[name.lower()]["unit"])
    flags=np.zeros(zone.shape,dtype="uint16")
    for index,layer in enumerate(arrays):
        flags |= (~np.isfinite(layer)).astype("uint16") << index
    bits,counts=np.unique(flags[zone & ~complete],return_counts=True)
    gaps=[{"missing_features":[name for i,name in enumerate(FEATURES) if int(bit) & (1 << i)],
           "cells":int(count)} for bit,count in zip(bits,counts,strict=True)]
    baseline_manifest_sha=sha256(baseline/"manifest.json")
    record={key:manifest[key] for key in ("year","ndvi_period","study_area","study_area_km2","zone_cells",
                                         "study_sha256","original_study","grid")}
    record.update(recipe=RECIPE,features=FEATURES,factors=factors,common_valid_cells=int(complete.sum()),
                  missing_center_cells=int((zone & ~complete).sum()),missing_patterns=gaps,
                  baseline_manifest_sha256=baseline_manifest_sha,publication_allowed=False,
                  cover=cover_evidence,lulc_strata=LULC,guide_lulc_codes=GUIDE_LULC,
                  awc_rule={"elevated":"100–150 nominal, code 1","medium":"50 à <100 nominal, code 2",
                            "low":"<50 nominal, code 3","hw_sd_code_to_class":AWC_CLASS.tolist()},
                  ls_manifest="manifest-ls90.json",native_d8_sha256=sha256(output/"flow.tif"),
                  vegetation={"valid":int(np.isfinite(vegetation).sum()),"formula":"classes_ndvi + classes_lulc",
                              "class_thresholds":[2,4,6,8]},
                  files=sorted(path.name for path in output.iterdir() if path.is_file())+
                  ["comparaison-facteurs.json"])
    save_json(output/"comparaison-facteurs.json",comparison)
    save_json(output/"manifest.json",record)
    return record,arrays,zone,grid


def terrain_dynamic(cache, rows, cols, grid):
    expected=annual_raw.requirements(2026)
    def sources(keys,family):
        folder=cache/family/"2026"
        paths=[]
        for key in keys:
            path=folder/key
            if not path.is_file() and family=="fews-ndvi":
                path=path.with_name(path.stem+"m.tif")
            if not path.is_file():
                raise FileNotFoundError(path)
            paths.append(path)
        return paths
    ndvi=sources(expected["ndvi"],"fews-ndvi")
    rain=sources(expected["cumul"],"rfe2")
    r0,c0=min(rows),min(cols)
    width,height=max(cols)-c0+1,max(rows)-r0+1
    win=Window(c0,r0,width,height)
    local={**grid,"width":width,"height":height,"transform":window_transform(win,grid["transform"])}
    layers=annual_raw.factor_group("ndvi",ndvi,local)
    layers.update(annual_raw.factor_group("cumul",rain,local))
    evidence={path.name:sha256(path) for path in [*ndvi,*rain]}
    return {(r,c):{key:float(data[r-r0,c-c0]) for key,data in layers.items()} for r,c in zip(rows,cols)},evidence


def resample_rows(previous, cache, values, zone, grid):
    training=read_csv(previous/"base-hybride.csv")
    held=read_csv(previous/"terrain-reserve.csv")
    transformed=projected(training+held)
    rc=[]
    for row,(x,y) in zip(training+held,transformed,strict=True):
        if (int(row["pixel_x"]),int(row["pixel_y"]))!=(int(np.floor(x/1000)),int(np.floor(y/1000))):
            raise ValueError(f"Coordonnées incohérentes pour {row['id']}.")
        c,r=np.floor((~grid["transform"])*(x,y)).astype(int)
        rc.append((int(r),int(c)))
    field=[(r,c) for row,(r,c) in zip(training+held,rc,strict=True) if row["label_type"]=="terrain"]
    dynamic,evidence=terrain_dynamic(cache,*zip(*field),grid)
    admitted,test,checks=[],[],[]
    for index,(row,(r,c)) in enumerate(zip(training+held,rc,strict=True)):
        is_holdout=index>=len(training)
        inside=0<=r<zone.shape[0] and 0<=c<zone.shape[1] and zone[r,c]
        if not inside:
            flags="hors_polygone"
            new={key:np.nan for key in FEATURES}
        else:
            new=dict(zip(FEATURES,values[:,r,c].tolist(),strict=True))
            if row["label_type"]=="terrain":
                new.update(dynamic[(r,c)])
            flags=",".join(key for key,value in new.items() if not np.isfinite(value))
        audit={key:row[key] for key in ("id","longitude","latitude","class","source","label_type","factor_year","block")}
        audit.update(row=r,column=c,split="terrain_reserve" if is_holdout else "apprentissage",
                     exclusion=flags,**{key:value if np.isfinite(value) else "" for key,value in new.items()})
        checks.append(audit)
        if flags:
            continue
        target=test if is_holdout else admitted
        target.append({**row,**new})
    return admitted,test,checks,evidence


def fit_revision(previous, cache, output, study, values, zone, grid):
    training,test,checks,field_sources=resample_rows(previous,cache,values,zone,grid)
    output.mkdir()
    write_csv(output/"reechantillonnage.csv",checks)
    actual=np.asarray([int(row["class"]) for row in training])
    if set(actual)!=set(CLASSES) or len(test)!=4:
        raise ValueError("Les cinq classes ou le contrôle terrain réservé ne sont pas tous exploitables.")
    distance=float(cKDTree(projected(test)).query(projected(training))[0].min())
    if distance<BUFFER_M:
        raise ValueError("Le tampon du contrôle terrain réservé n’est pas respecté.")
    x=np.asarray([[row[key] for key in FEATURES] for row in training])
    groups=np.asarray([row["block"] for row in training])
    weights=np.asarray([2.0 if row["label_type"]=="terrain" else .5 if row["source"]==DJIBO else 1.0
                        for row in training])
    is_field=np.asarray([row["label_type"]=="terrain" for row in training])
    split=StratifiedGroupKFold(n_splits=5,shuffle=True,random_state=42)
    cv=np.zeros(len(x),dtype=int)
    folds=[]
    forest=RandomForestClassifier(n_estimators=200,class_weight="balanced",random_state=42,n_jobs=2)
    for learn,valid in split.split(x,actual,groups):
        forest.fit(x[learn],actual[learn],sample_weight=weights[learn])
        cv[valid]=forest.predict(x[valid])
        folds.append({"test_count":int(valid.size),"missing_training_classes":sorted(set(CLASSES)-set(actual[learn]))})
    forest.fit(x,actual,sample_weight=weights)
    model=output/"rf-hybride-classe1.joblib"
    dump(forest,model)
    terrain_y=np.asarray([int(row["class"]) for row in test])
    terrain_predictions=forest.predict([[row[key] for key in FEATURES] for row in test])
    validation=scores(terrain_y,terrain_predictions)
    validation["predictions"]=[dict(id=row["id"],actual=int(y),predicted=int(pred))
                               for row,y,pred in zip(test,terrain_y,terrain_predictions,strict=True)]
    records={"status":"exploratory_hybrid","recipe":RECIPE,"training_year":2025,"field_factor_year":2026,
             "publication_allowed":False,"features":FEATURES,"class_order":list(CLASSES),
             "model_sha256":sha256(model),"stack_sha256":sha256(study/"predictors.tif"),
             "training_n":len(training),"training_counts":dict(Counter(row["class"] for row in training)),
             "training_minmax":dict(zip(FEATURES,np.column_stack((x.min(0),x.max(0))).tolist(),strict=True)),
             "training_categories":{name:np.unique(x[:,i]).tolist() for i,name in enumerate(FEATURES) if name in CATEGORICAL},
             "class1_total":sum(row["class"]=="1" and row["split"]=="apprentissage" for row in checks),
             "class1_complete":sum(row["class"]=="1" for row in training),
             "cartographic_cv":scores(actual[~is_field],cv[~is_field]),"field_validation":validation,
             "training_exclusions":dict(Counter(row["exclusion"] for row in checks if row["exclusion"])),
             "field_reference_status":"concordance documentaire, validation terrain incomplète",
             "class1_reference":"étiquettes cartographiques du RF antérieur",
             "minimum_distance_to_reserved_m":distance,"spatial_folds":folds,
             "source_tables":{name:sha256(previous/name) for name in ("base-hybride.csv","terrain-reserve.csv")},
             "field_dynamic_sources":field_sources}
    save_json(output/"validation-rf.json",records)
    return records


def compare_maps(baseline, updated):
    with rio.open(baseline/"carte-experimentale/prediction.tif") as before, \
            rio.open(updated/"carte-experimentale/prediction.tif") as after:
        old,new=before.read(1),after.read(1)
    cross=np.bincount((old.astype("uint16")*6+new).ravel(),minlength=36).reshape(6,6)
    common=(old>0)&(new>0)
    same=int((common & (old==new)).sum())
    with (updated/"carte-experimentale/comparaison-carte.csv").open("w",encoding="utf-8-sig",newline="") as stream:
        writer=csv.writer(stream,delimiter=";")
        writer.writerow(["classe_2025_initiale","classe_2025_revisee","cellules"])
        writer.writerows((i,j,int(cross[i,j])) for i in range(6) for j in range(6) if i+j)
    return {"common":int(common.sum()),"same":same,"changed":int(common.sum())-same,
            "newly_classified":int(cross[0,1:].sum()),"newly_unclassified":int(cross[1:,0].sum())}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("baseline","hydro","cover","cover-evidence","previous-model","cache","output"):
        parser.add_argument(f"--{name}",required=True,type=Path)
    args=parser.parse_args()
    output=args.output
    staging=output.with_name(output.name+".partial")
    if output.exists() or staging.exists():
        raise FileExistsError("Choisir un nouveau dossier ou conserver le dossier intermédiaire avant reprise.")
    staging.mkdir(parents=True)
    cover_evidence=json.loads(args.cover_evidence.read_bytes())
    manifest,values,zone,grid=study_layers(args.baseline,args.hydro,args.cover,cover_evidence,staging)
    print("Pile révisée",manifest["common_valid_cells"],manifest["missing_patterns"],flush=True)
    report=fit_revision(args.previous_model,args.cache,staging/"modele",staging,values,zone,grid)
    print("RF",report["training_n"],report["training_counts"],report["training_exclusions"],flush=True)
    products=staging/"carte-experimentale"
    create_map(staging/"modele",staging,products)
    comparison=compare_maps(args.baseline,staging)
    save_json(staging/"comparaison-carte.json",comparison)
    manifest["files"].extend(["comparaison-carte.json","modele/validation-rf.json","modele/reechantillonnage.csv"])
    save_json(staging/"manifest.json",manifest)
    package(staging,products,manifest)
    staging.replace(output)
    print("Comparaison des cartes",comparison,flush=True)


if __name__=="__main__":
    main()

