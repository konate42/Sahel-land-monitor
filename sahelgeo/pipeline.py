"""Build an AGRHYMET factor stack for an annual analysis."""
import argparse
import json
import logging
import os
from pathlib import Path
from uuid import uuid4

from .acquisition import acquire
from .annual_raw import NDVI_PERIOD, grid_for, prepare, requirements
from .annual_checks import document_methods
from .agrhymet_classes import classify_factors
from .historical import sha256, zone_geometry


def run(raw, year, output, cache, *, archives=None, online=True, progress=lambda *_: None,
        source_bundle=None, source_hashes=None, previous=None):
    if not 2012 <= year <= 2100:
        raise ValueError("Année hors plage de la recette annuelle.")
    geometry, _ = zone_geometry(raw)
    grid_for(geometry)
    output.mkdir(parents=True, exist_ok=False)
    logger = logging.getLogger(f"sahelgeo.{output.resolve()}")
    handler = logging.FileHandler(output / "execution.log", encoding="utf8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    def update(percent, message):
        logger.info("%s %% %s", percent, message)
        progress(percent, message)

    try:
        update(1, "Recherche des sources")
        if source_bundle is None:
            source_bundle = acquire(year, cache, archives, geometry=geometry,
                                    online=online, progress=update)
        files, provenance, errors = source_bundle
        assets = set().union(*requirements(year, geometry).values())
        provenance = {name: dict(source) for name, source in provenance.items() if name in assets}
        for message in errors.values():
            update(50, message)
        result = prepare(files, year, geometry, output, lambda p, m: update(51 + round(p * .42), m),
                         source_hashes=source_hashes, previous=previous)
        for name, source in provenance.items():
            source["sha256"] = result["sources_sha256"].get(name) or source.get("sha256")
            if files[name].suffix.lower() == ".bil":
                header = files[name].with_suffix(".hdr")
                if header.is_file():
                    source["header_sha256"] = sha256(header)
        result.update(
            source_provenance=provenance, source_errors=errors,
            status="factors_ready" if result["stack_complete"] else "factors_incomplete",
            operational_publication=False, rf_inference_executed=False,
            study_area=geometry, hydrology=result["factors"]["flow"].get("domain", {}),
            agrhymet_guide="Guide_formation_degradationterres2015_Togo (2).ppt et adaptation du mémoire Niger",
            classification="en attente d’un modèle entraîné et validé pour cette recette",
        )
        update(94, "Contrôles méthodologiques et classes thématiques documentées")
        document_methods(result)
        classify_factors(output, result)
        result["files"].append("execution.log")
        (output / "manifest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
        update(100, "Facteurs prêts" if result["stack_complete"] else "Facteurs incomplets")
        return result
    except Exception:
        logger.exception("Exécution interrompue")
        raise
    finally:
        logger.removeHandler(handler)
        handler.close()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--year", type=int, required=True)
    cli.add_argument("--zone", type=Path, required=True)
    data = Path(os.environ.get("SAHELGEO_DATA", "data"))
    cli.add_argument("--output", type=Path, default=data / "runs" / uuid4().hex)
    cli.add_argument("--cache", type=Path, default=data / "cache")
    cli.add_argument("--archives", type=Path, default=os.environ.get("SAHELGEO_ARCHIVES"))
    cli.add_argument("--ndvi-period", choices=(NDVI_PERIOD,), default=NDVI_PERIOD)
    cli.add_argument("--offline", action="store_true")
    args = cli.parse_args()
    run(json.loads(args.zone.read_text(encoding="utf-8-sig")), args.year, args.output, args.cache,
        archives=args.archives, online=not args.offline, progress=print)
    print(f"Résultats : {args.output.resolve()}")


if __name__ == "__main__":
    main()
