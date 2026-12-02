def report_pdf(folder,statistics,metadata):
 from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, Image
 from reportlab.lib.styles import getSampleStyleSheet
 from xml.sax.saxutils import escape

 styles=getSampleStyleSheet()
 story=[Paragraph('Sahel GeoDegradation — Dégradation des terres',styles['Title'])]
 story+=[Table([['Classe','Superficie km²','% classé']]+[[str(r['code']),f"{r['area_km2']:.3f}",'—' if r['percent'] is None else f"{r['percent']:.2f}"] for r in statistics['class_rows']])]
 story.append(Paragraph('Couverture : %.2f %% de la zone totale. Surface sans données : %.2f km².' % (statistics['coverage_percent'], max(0, statistics['unknown_area_km2'])), styles['BodyText']))
 img=Image(str(folder/'preview.png'));factor=min(450/img.imageWidth,300/img.imageHeight);img.drawWidth=img.imageWidth*factor;img.drawHeight=img.imageHeight*factor;story+=[img]
 story.append(Paragraph('Informations et limites',styles['Heading2']))
 story.append(Paragraph('RF expérimental · résultat provisoire. Aucune métrique terrain ; Data_djibo exclu. Les pourcentages par classe utilisent la surface classée.',styles['BodyText']))
 if metadata.get('result_origin')=='slm_original_rf_local':
  story.append(Paragraph('Exécution locale Python sur les rasters audités.',styles['BodyText']))
 for text in metadata['limitations']:story+=[Paragraph(escape(text),styles['BodyText']),Spacer(1,6)]
 if statistics.get('outside_training_range_km2') is not None:
  story.append(Paragraph('Hors plage d’apprentissage : %.2f km² (diagnostic, pas validation).' % statistics['outside_training_range_km2'],styles['BodyText']))
 if metadata.get('model_version_id'):story+=[Paragraph('Version sauvegardée : '+escape(metadata['model_version_id'])+' ; aucun réentraînement pendant cette analyse.',styles['BodyText']),Paragraph('Modèle SHA-256 : '+escape(metadata['model_artifact_sha256']),styles['BodyText'])]
 story+=[Paragraph('Empreinte : '+metadata['execution_evidence']['expression_sha256'],styles['BodyText'])]
 for k,v in metadata['sources'].items():story+=[Paragraph(escape(k+' : '+v['asset']),styles['BodyText'])]
 SimpleDocTemplate(str(folder/'report.pdf')).build(story)

def write_products(folder, classes, extra, areas, transform, *, crs='EPSG:4326', preview_classes=None):
    """Write common RF rasters and statistics for both prediction engines."""
    import csv

    import numpy as np
    import rasterio
    from PIL import Image as RasterImage

    from .recipes import CLASSES

    height, width = classes.shape
    classes = classes.copy()
    classes[areas == 0] = 0
    if not np.any(classes > 0):
        raise ValueError('Aucun pixel RF exploitable sur cette zone. Vérifier la couverture des onze sources.')
    with rasterio.open(folder / 'prediction.tif', 'w', driver='GTiff', height=height,
                       width=width, count=1, dtype='uint8', crs=crs,
                       transform=transform, nodata=0, compress='deflate') as raster:
        raster.write(classes, 1)

    preview = classes if preview_classes is None else preview_classes
    rgba = np.zeros((*preview.shape, 4), dtype='uint8')
    classified = float(areas[classes > 0].sum())
    unknown = float(areas[classes == 0].sum())
    support = classified + unknown
    rows = []
    for code, (label, color) in CLASSES.items():
        mask = classes == code
        rgb = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
        rgba[preview == code] = rgb + [255]
        amount = float(areas[mask].sum())
        rows.append({'code': code, 'label': label, 'color': color, 'area_km2': amount,
                     'percent': 100 * amount / classified, 'percent_total': 100 * amount / support})
    RasterImage.fromarray(rgba).save(folder / 'preview.png')

    fields = ['code', 'label', 'area_km2', 'percent', 'percent_total']
    with (folder / 'statistics.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows([{key: row[key] for key in fields} for row in rows])
        writer.writerow({'code': 0, 'label': 'Sans données (masqués)', 'area_km2': unknown,
                         'percent': None, 'percent_total': 100 * unknown / support})

    return {
        'total_area_km2': support,
        'classified_area_km2': classified,
        'unknown_area_km2': unknown,
        'coverage_percent': 100 * (classified / support),
        'outside_training_range_km2': float(areas[(classes > 0) & (extra == 1)].sum()),
        'class_rows': rows,
        'percentage_denominator': 'classified_area_km2; percent_total uses total_area_km2',
        'field_validation_metrics': None,
    }




def hybrid_report_pdf(folder, statistics, metadata, report):
    """Render the pilot and distinguish cartographic scores from the reserved terrain check."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()
    title = ParagraphStyle("MapTitle", parent=styles["Title"], fontSize=23, leading=28,
                           alignment=TA_CENTER, textColor=colors.HexColor("#183932"))
    accent = ParagraphStyle("MapStatus", parent=styles["BodyText"], alignment=TA_CENTER,
                            fontSize=11, leading=14, textColor=colors.HexColor("#80430e"))
    heading = ParagraphStyle("MapHeading", parent=styles["Heading2"], textColor=colors.HexColor("#183932"))
    rows = [["", "Classe", "Superficie (km²)", "Part classée"]]
    for row in statistics["class_rows"]:
        rows.append(["", f"{row['code']}  {row['label']}", f"{row['area_km2']:.2f}",
                     f"{row['percent']:.1f} %"])
    table = Table(rows, colWidths=(12, 235, 110, 90), hAlign="CENTER")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#183932")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.HexColor("#f0f5f2"), colors.white]),
        ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        *[("BACKGROUND", (0, index), (0, index), colors.HexColor(row["color"]))
          for index, row in enumerate(statistics["class_rows"], 1)],
    ]))
    national = bool(metadata.get("original_study"))
    transfer = metadata.get("transfer_experimental")
    image = Image(str(folder / "preview.png"))
    if transfer:
        from io import BytesIO
        from PIL import Image as PILImage

        composed = BytesIO()
        with PILImage.open(folder / "preview.png") as preview, PILImage.open(folder / "nodata.png") as nodata:
            PILImage.alpha_composite(preview.convert("RGBA"), nodata.convert("RGBA")).save(composed, "PNG")
        composed.seek(0)
        image = Image(composed)
    scale = min((440 if national else 210) / image.imageWidth, (225 if national else 175) / image.imageHeight)
    image.drawWidth = image.imageWidth * scale
    image.drawHeight = image.imageHeight * scale
    documentary = report["field_validation"]
    holdout_n = sum(documentary["support_by_class"].values())
    story = [
        Paragraph("Dégradation des terres" if transfer else "Dégradation des terres au Niger", title),
        Paragraph(metadata.get("subtitle") or f"Pilote {metadata['analysis_year']} - Random Forest hybride expérimental", accent),
        Paragraph(metadata["title"] if national or metadata.get("revision")
                  else "Non validée sur le terrain pour la classe 1", accent),
        Spacer(1, 16), image, Spacer(1, 14), table,
        Paragraph("Apprentissage et contrôle", heading),
        Paragraph(f"{report['training_n']} pixels, onze facteurs AGRHYMET. "
                  f"{report['class1_complete']} points de classe 1 disposent des onze facteurs sur "
                  f"{report['class1_total']} candidats. Leurs étiquettes sont cartographiques.",
                  styles["BodyText"]),
        Spacer(1, 6),
        Paragraph(f"Exactitude sur étiquettes cartographiques hors pli "
                  f"{100 * report['cartographic_cv']['accuracy']:.1f} %. "
                  f"Contrôle terrain documentaire réservé {100 * documentary['accuracy']:.1f} % "
                  f"sur {holdout_n} points. La provenance individuelle des étiquettes terrain "
                  f"reste à certifier.", styles["BodyText"]),
        Spacer(1, 6),
        Paragraph(f"{metadata['prediction_cells']} cellules prédites. "
                  f"{metadata['outside_training_cells']} dépassent une plage ou une catégorie "
                  f"observée à l'apprentissage. Les superficies utilisent la grille équivalente EPSG:6933.",
                  styles["BodyText"]),
    ]
    if national or transfer:
        label = "la zone analysée" if transfer else "la limite originale"
        nodata_label = " (en gris sur la carte)" if transfer else ""
        story.extend([
            Spacer(1, 6),
            Paragraph(f"Superficie de {label} {statistics['total_area_km2']:,.1f} km². "
                      f"Surface classée {statistics['classified_area_km2']:,.1f} km² "
                      f"({statistics['coverage_percent']:.2f} %). "
                      f"Surface sans données {statistics['unknown_area_km2']:,.1f} km²{nodata_label}. "
                      f"Classe 1 issue de la carte multicritère, sans validation de terrain.", styles["BodyText"])
        ])
    if metadata.get("transfer_experimental"):
        story.append(Paragraph(
            f"RF entraîné en {metadata['training_year']}. Transférabilité temporelle et géographique non validée.",
            styles["BodyText"]))
    SimpleDocTemplate(str(folder / "report.pdf"), title=f"Carte hybride expérimentale {metadata['analysis_year']}",
                      leftMargin=52, rightMargin=52, topMargin=44, bottomMargin=44).build(story)
