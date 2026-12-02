"""Local FastAPI service with persistent job status and a single processing worker."""
import json
import logging
import os
import re
import shutil
from datetime import datetime, timezone
from time import sleep
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from threading import Event, Lock
from zipfile import BadZipFile, ZipFile
from typing import Literal
from uuid import UUID, uuid4

from filelock import FileLock
from fastapi import FastAPI, HTTPException, Request as HttpRequest
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import historical, operational, pipeline
from .annual_raw import LABELS, grid_for

WEB = Path(__file__).with_name("web")
DATA = Path(os.environ.get("SAHELGEO_DATA", "data")).resolve()
JOBS = DATA / "jobs"
SUBMISSION_LOCK = Lock()
STATUS_LOCK = Lock()
STOPPING = Event()
RESUMABLE = {"interrupted", "failed", "factors_incomplete"}
ANNUAL = {"manifest.json", "execution.log", "predictors.tif", "rf-compatibility.json",
          "indice-fse.tif", "indice-re.tif", "indice-vegetation.tif", "classes-vegetation.tif", "ls.tif",
          *(f"{name}.tif" for name in LABELS), *(f"classes-{name}.tif" for name in LABELS)}
HISTORICAL = {"prediction.tif", "statistics.csv", "statistics.json", "metadata.json", "report.pdf", "preview.png", "nodata.png"}
EXPERIMENTAL = historical.ROOT / "evidence" / "harmonisation-2025-2026" / "carte-experimentale"
EXPERIMENTAL_HYBRID = historical.ROOT / "evidence" / "rf-hybride-classe1" / "carte-experimentale"
EXPERIMENTAL_STUDY = historical.ROOT / "evidence" / "niger-complet-2025" / "carte-experimentale"
EXPERIMENTAL_STUDY_REVISED = historical.ROOT / "evidence" / "niger-complet-2025-revise" / "carte-experimentale"
NIGER_2024_JOB = "2a3d3583254b4383bb948542df83dfcd"
PUBLISHED_JOBS = Path(os.environ.get("SAHELGEO_PUBLISHED_JOBS",
                                      historical.ROOT / "evidence" / "webgis-jobs"))
REQUIRE_USER = os.environ.get("SAHELGEO_REQUIRE_USER") == "1"
MAX_ACTIVE = int(os.environ.get("SAHELGEO_MAX_ACTIVE_JOBS", "0"))
MIN_FREE = int(os.environ.get("SAHELGEO_MIN_FREE_GIB", "0")) * 1024**3
COMPARISON = Path(os.environ.get("SAHELGEO_COMPARISON", historical.ROOT / "evidence" / "national-comparison-2024-2026"))
EXPERIMENTAL_FILES = {"metadata.json", "statistics.json", "statistics.csv", "prediction.tif",
                      "preview.png", "report.pdf", "facteurs-agrhymet.zip"}


def experimental_folder():
    if all((EXPERIMENTAL_STUDY_REVISED / name).is_file() for name in EXPERIMENTAL_FILES):
        return EXPERIMENTAL_STUDY_REVISED
    if (EXPERIMENTAL_STUDY / "report.pdf").is_file() and (EXPERIMENTAL_STUDY / "facteurs-agrhymet.zip").is_file():
        return EXPERIMENTAL_STUDY
    return EXPERIMENTAL_HYBRID if (EXPERIMENTAL_HYBRID / "report.pdf").is_file() else EXPERIMENTAL


def env_path(name):
    value = os.environ.get(name)
    return Path(value).resolve() if value else None


def configuration():
    default = historical.ROOT / "examples" / "automatisation-revisee.json"
    return env_path("SAHELGEO_REVISED_CONFIG") or (default if default.is_file() else None)


def sources(config):
    spec = json.loads(config.read_text(encoding="utf-8-sig")) if config else {}
    cache = env_path("SAHELGEO_CACHE") or ((config.parent / spec["cache"]).resolve() if "cache" in spec else DATA / "cache")
    default = historical.ROOT / "examples" / "archives-niger-2025.json"
    archives = env_path("SAHELGEO_ARCHIVES") or (default if default.is_file() else None)
    return cache, archives


def write_status(folder, state):
    with STATUS_LOCK:
        temporary = folder / "status.tmp"
        temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
        for attempt in range(6):
            try:
                temporary.replace(folder / "status.json")
                return
            except PermissionError as error:
                if getattr(error, "winerror", None) not in (5, 32) or attempt == 5:
                    raise
                sleep(.025 * (attempt + 1))


def read_status(path):
    with STATUS_LOCK:
        return json.loads(path.read_bytes())


@asynccontextmanager
async def lifespan(app):
    JOBS.mkdir(parents=True, exist_ok=True)
    with FileLock(str(DATA / "service.lock"), timeout=0):
        for path in JOBS.glob("*/status.json"):
            state = read_status(path)
            if state["status"] in ("queued", "running"):
                state.update(status="interrupted", message="Service arrêté pendant l’analyse. Utilisez Reprendre.")
                write_status(path.parent, state)
        STOPPING.clear()
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="sahelgeo") as worker:
            app.state.worker = worker
            try:
                yield
            finally:
                STOPPING.set()
                worker.shutdown(cancel_futures=True)


app = FastAPI(title="Sahel GeoDegradation", lifespan=lifespan,
              docs_url=None if REQUIRE_USER else "/docs", redoc_url=None if REQUIRE_USER else "/redoc",
              openapi_url=None if REQUIRE_USER else "/openapi.json")


@app.middleware("http")
async def require_gateway_identity(request, call_next):
    if REQUIRE_USER and request.url.path != "/livez":
        user = request.headers.get("x-sahelgeo-user", "")
        if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", user):
            return JSONResponse({"detail": "Authentification requise."}, status_code=401)
        if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"detail": "Requête provenant d’un autre site refusée."}, status_code=403)
        request.state.owner = user
    return await call_next(request)


@app.get("/livez", include_in_schema=False)
def live():
    return {"status": "ok", "service": ("sahel-geodegradation-windows" if os.environ.get("SAHELGEO_WINDOWS_LAUNCHER") == "1" else "sahel-geodegradation")}

app.mount("/assets", StaticFiles(directory=WEB), name="assets")


class Request(BaseModel):
    year: int = Field(ge=2012, le=2100)
    geometry: dict
    ndvi_period: Literal["may-oct"] = "may-oct"


def execute(folder, state, request, resume=False):
    def update(percent, message):
        if STOPPING.is_set():
            raise InterruptedError("Service arrêté pendant l’analyse. Utilisez Reprendre.")
        state.update(status="running", progress=percent, message=message)
        write_status(folder, state)

    try:
        output = folder / "products"
        update(0, "Démarrage")
        if state["mode"] == "historical":
            historical.run(request.geometry, env_path("SAHELGEO_HISTORICAL"), output, update)
            state.update(status="complete", message="Reproduction historique expérimentale")
        else:
            config = configuration()
            cache, archives = sources(config)
            options = {"archives": archives,
                       "online": os.environ.get("SAHELGEO_OFFLINE") != "1", "progress": update}
            if config is None:
                result = pipeline.run(request.geometry, request.year, output, cache, **options)
                message = ("Facteurs prêts · modèle AGRHYMET à valider" if result["stack_complete"]
                           else "Facteurs incomplets · consulter les sources manquantes")
            else:
                model = env_path("SAHELGEO_REVISED_MODEL") or EXPERIMENTAL_STUDY_REVISED.parent / "modele"
                result = operational.run(request.geometry, request.year, output, cache,
                                         config=config, model=model, resume=resume, **options)
                message = result["classification"]
            state.update(status=result["status"], message=message)
    except InterruptedError as error:
        state.update(status="interrupted", message=str(error))
    except (ValueError, OSError) as error:
        state.update(status="failed", message=str(error))
    except Exception:
        logging.getLogger(__name__).exception("Analyse interrompue")
        state.update(status="failed", message="Erreur du moteur. Consulter le journal du serveur.")
    write_status(folder, state)


def check_zone(request, mode):
    try:
        if mode == "annual" and configuration():
            operational.season_ready(request.year)
            geometry, _, grid = operational.geometry_and_grid(request.geometry)
        else:
            geometry, _ = historical.zone_geometry(request.geometry)
            grid = grid_for(geometry) if mode == "annual" else None
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise HTTPException(422, str(error)) from error
    return geometry, grid


def ensure_capacity():
    if MIN_FREE:
        cache, _ = sources(configuration())
        for directory in {DATA, cache}:
            if shutil.disk_usage(directory).free < MIN_FREE:
                raise HTTPException(507, "Stockage insuffisant pour démarrer une analyse.")
    if MAX_ACTIVE:
        active = sum(read_status(path)["status"] in ("queued", "running") for path in JOBS.glob("*/status.json"))
        if active >= MAX_ACTIVE:
            raise HTTPException(429, "La file d’attente est pleine. Réessayez après une analyse terminée.")


def submit(request, mode, owner=None):
    geometry, _ = check_zone(request, mode)
    request = request.model_copy(update={"geometry": geometry})
    with SUBMISSION_LOCK:
        ensure_capacity()
        job = uuid4().hex
        folder = JOBS / job
        folder.mkdir()
        state = {"id": job, "mode": mode, "year": request.year, "status": "queued", "progress": 0,
                 "message": "En attente", "geometry": geometry, "owner": owner,
                 "created_at": datetime.now(timezone.utc).isoformat(),
                 "can_resume": mode == "annual" and configuration() is not None}
        write_status(folder, state)
        app.state.worker.submit(execute, folder, state.copy(), request)
    return state


@app.get("/")
def home():
    return FileResponse(WEB / "index.html")


@app.get("/api/region")
def region():
    return historical.reference()


def national_jobs():
    index = PUBLISHED_JOBS / "national-maps.json"
    candidates = json.loads(index.read_bytes()) if index.is_file() else {"2024": NIGER_2024_JOB}
    result = {}
    for year, job in candidates.items():
        if re.fullmatch(r"[a-f0-9]{32}", job) and (PUBLISHED_JOBS / job / "status.json").is_file():
            result[year] = job
    return result


@app.get("/api/capabilities")
def capabilities():
    folder = experimental_folder()
    return {"historical": env_path("SAHELGEO_HISTORICAL") is not None,
            "experimental_map": (folder / "metadata.json").is_file(),
            "experimental_pdf": (folder / "report.pdf").is_file(),
            "experimental_study": folder in (EXPERIMENTAL_STUDY, EXPERIMENTAL_STUDY_REVISED),
            "experimental_study_revised": folder == EXPERIMENTAL_STUDY_REVISED,
            "national_jobs": national_jobs(),
            "annual_operational_publication": False}


def comparison_catalog():
    path = COMPARISON / "catalog.json"
    if not path.is_file():
        raise HTTPException(404, "Comparaison nationale indisponible.")
    return json.loads(path.read_bytes())


@app.get("/api/national-comparison")
def comparison():
    catalog = comparison_catalog()
    for year, entry in catalog["years"].items():
        job = national_jobs().get(year)
        if year == "2025":
            folder = EXPERIMENTAL_STUDY_REVISED
        elif job:
            folder = PUBLISHED_JOBS / job / "products"
        else:
            raise HTTPException(404, f"Carte {year} indisponible.")
        raster = folder / "prediction.tif"
        if not raster.is_file() or historical.sha256(raster) != entry["prediction_sha256"]:
            raise HTTPException(409, f"Les produits comparatifs doivent être actualisés pour {year}.")
        entry.pop("source_sha256")
    return JSONResponse(catalog, headers={"Cache-Control": "no-store"})


@app.get("/api/national-comparison/files/{name}")
def comparison_asset(name: str, version: str):
    catalog = comparison_catalog()
    if catalog["assets"].get(name) != version:
        raise HTTPException(404, "Fichier ou version inconnue.")
    path = COMPARISON / name
    if not path.is_file() or historical.sha256(path) != version:
        raise HTTPException(409, "Le fichier comparatif a changé.")
    return FileResponse(path, headers={"Cache-Control": "no-cache"})


@app.get("/api/national-comparison/{year}/prediction.tif")
def comparison_prediction(year: str, version: str):
    catalog = comparison_catalog()
    entry = catalog["years"].get(year)
    if not entry or entry["prediction_sha256"] != version:
        raise HTTPException(404, "Carte ou version inconnue.")
    if year == "2025":
        folder = EXPERIMENTAL_STUDY_REVISED
    else:
        job = national_jobs().get(year)
        if not job:
            raise HTTPException(404, "Carte inconnue.")
        folder = PUBLISHED_JOBS / job / "products"
    path = folder / "prediction.tif"
    if not path.is_file() or historical.sha256(path) != version:
        raise HTTPException(409, "La carte publiée a changé.")
    return FileResponse(path, filename=f"niger-{year}-degradation.tif", headers={"Cache-Control": "no-cache"})


@app.get("/api/experimental-map/{name}")
def experimental_product(name: str):
    folder = experimental_folder()
    if name not in EXPERIMENTAL_FILES or not (folder / name).is_file():
        raise HTTPException(404, "Carte expérimentale indisponible")
    return FileResponse(folder / name, headers={"Cache-Control": "no-cache"})



@app.get("/api/annual-catalog")
def annual_catalog():
    config = configuration()
    cache, archives = sources(config)
    return {"revised": config is not None,
            "years": operational.cached_seasons(cache, archives),
            "scope": "Inventaire local des saisons FEWS et RFE. La couverture dépend de la zone."}


@app.post("/api/annual-preflight")
def annual_preflight(request: Request):
    geometry, grid = check_zone(request, "annual")
    config = configuration()
    cache, archives = sources(config)
    if not config:
        return {"width": grid["width"], "height": grid["height"],
                "season_in_cache": request.year in operational.cached_seasons(cache, archives)}
    report = operational.inventory(geometry, request.year, cache, archives, config)
    return {"width": grid["width"], "height": grid["height"], **report}


@app.post("/api/import-shapefile")
async def import_shapefile(request: HttpRequest):
    from pyogrio import read_dataframe
    from pyogrio.errors import DataSourceError, DataLayerError
    from shapely.geometry import mapping
    from shapely.ops import unary_union

    try:
        with TemporaryDirectory(dir=DATA) as temporary:
            path = Path(temporary) / "zone.zip"
            size = 0
            with path.open("wb") as stream:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > 32 * 1024**2:
                        raise ValueError("Archive ZIP de plus de 32 Mio.")
                    stream.write(chunk)
            with ZipFile(path) as archive:
                entries = archive.infolist()
                members = [PurePosixPath(entry.filename) for entry in entries if not entry.is_dir()]
                if any(member.is_absolute() or ".." in member.parts or chr(92) in str(member) or ":" in str(member)
                       for member in members):
                    raise ValueError("Chemin de fichier ZIP non valide.")
                if sum(entry.file_size for entry in entries) > 128 * 1024**2:
                    raise ValueError("Archive décompressée de plus de 128 Mio.")
                layers = [member for member in members if member.suffix.lower() == ".shp"]
                if len(layers) != 1:
                    raise ValueError("Le ZIP doit contenir un seul shapefile.")
                layer = layers[0]
                extensions = {member.suffix.lower() for member in members
                              if member.parent == layer.parent and member.stem.lower() == layer.stem.lower()}
                if not {".shx", ".dbf", ".prj"}.issubset(extensions):
                    raise ValueError("Fichiers SHX, DBF et PRJ requis dans le ZIP.")
            frame = read_dataframe("zip://" + path.as_posix() + "!" + layer.as_posix(), columns=[])
            if frame.crs is None or frame.empty or not frame.geom_type.isin(["Polygon", "MultiPolygon"]).all():
                raise ValueError("Le shapefile doit contenir des polygones et un système de coordonnées.")
            if not frame.is_valid.all():
                raise ValueError("Le shapefile contient des géométries non valides.")
            geometry, _, _ = operational.geometry_and_grid(mapping(unary_union(frame.to_crs(4326).geometry)))
            return geometry
    except (OSError, ValueError, BadZipFile, DataSourceError, DataLayerError) as error:
        raise HTTPException(422, str(error)) from error


@app.post("/api/jobs/{job}/resume", status_code=202)
def resume_job(job: UUID, http: HttpRequest):
    with SUBMISSION_LOCK:
        owner = getattr(http.state, "owner", None)
        state = load_job(job, owner)
        state.pop("files", None)
        if not state.get("can_resume") or state["status"] not in RESUMABLE:
            raise HTTPException(409, "Cette analyse ne peut pas être reprise.")
        ensure_capacity()
        folder = JOBS / job.hex
        request = Request(year=state["year"], geometry=state["geometry"])
        state.update(status="queued", message="Reprise en attente")
        write_status(folder, state)
        app.state.worker.submit(execute, folder, state.copy(), request, True)
        return state


@app.post("/api/jobs", status_code=202)
def create(request: Request, http: HttpRequest):
    return submit(request, "annual", getattr(http.state, "owner", None))


@app.get("/api/jobs")
def history(http: HttpRequest, limit: int = 100, offset: int = 0):
    if not 1 <= limit <= 100 or offset < 0:
        raise HTTPException(422, "Pagination invalide.")
    owner = getattr(http.state, "owner", None)
    records = []
    for path in JOBS.glob("*/status.json"):
        state = read_status(path)
        if REQUIRE_USER and state.get("owner") != owner:
            continue
        created = state.get("created_at") or datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
        records.append({key: state[key] for key in ("id", "year", "mode", "status")} | {"created_at": created})
    records.sort(key=lambda record: (record["created_at"], record["id"]), reverse=True)
    return {"jobs": records[offset:offset+limit], "total": len(records)}


@app.post("/api/historical-jobs", status_code=202)
def create_historical(request: Request, http: HttpRequest):
    if env_path("SAHELGEO_HISTORICAL") is None:
        raise HTTPException(503, "Configurer SAHELGEO_HISTORICAL sur le serveur.")
    if request.year != 2025:
        raise HTTPException(422, "La reproduction utilise la référence historique 2025.")
    return submit(request, "historical", getattr(http.state, "owner", None))


def job_folder(job):
    working = JOBS / job.hex
    if (working / "status.json").is_file():
        return working
    return PUBLISHED_JOBS / job.hex


def load_job(job, owner=None):
    path = job_folder(job) / "status.json"
    if not path.is_file():
        raise HTTPException(404, "Analyse inconnue")
    state = read_status(path)
    if REQUIRE_USER and path.parent.parent == JOBS and state.get("owner") != owner:
        raise HTTPException(404, "Analyse inconnue.")
    if state["status"] in {"failed", "interrupted"}:
        state["files"] = ["execution.log"] if (path.parent / "products" / "execution.log").is_file() else []
    if state["status"] in ("complete", "blocked_compatibility", "factors_ready", "factors_incomplete"):
        allowed = HISTORICAL if state["mode"] == "historical" else ANNUAL
        if state["mode"] == "annual" and state["status"] == "complete":
            allowed = allowed | HISTORICAL
        state["files"] = sorted(name for name in allowed if (path.parent / "products" / name).is_file())
    return state


@app.get("/api/jobs/{job}")
def status(job: UUID, http: HttpRequest):
    state = load_job(job, getattr(http.state, "owner", None))
    state.pop("owner", None)
    return state


@app.get("/api/jobs/{job}/files/{name}")
def product(job: UUID, name: str, http: HttpRequest):
    if name not in load_job(job, getattr(http.state, "owner", None)).get("files", []):
        raise HTTPException(404, "Fichier indisponible")
    return FileResponse(job_folder(job) / "products" / name, headers={"Cache-Control": "no-cache"})


