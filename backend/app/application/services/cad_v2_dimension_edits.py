"""Fully matched dimension changes for known parametric designs."""
from __future__ import annotations

import re

from app.application.services.cad_v2_dimensions import NUMBER, UNIT, UNITS
from app.domain.cad_v2.compiler import UNIT_TO_MM
from app.domain.cad_v2.editing import EditPlan
from app.domain.cad_v2.models import CADDocumentIR


BOX_FIELDS = {
    "长度": "width", "板长": "width", "宽度": "depth", "板宽": "depth",
    "高度": "height", "厚度": "height", "板厚": "height",
    "水平孔距": "pitch_x", "横向孔距": "pitch_x", "水平孔中心距": "pitch_x",
    "垂直孔距": "pitch_y", "纵向孔距": "pitch_y", "垂直孔中心距": "pitch_y",
}


def dimension_edit(source: str, document: CADDocumentIR) -> EditPlan | None:
    if document.assembly or document.metadata.get("planning_mode") != "deterministic-explicit-plate":
        return None
    base = document.features[0]
    if base.type != "Box" or (base.params.width, base.params.depth, base.params.height) != ("width", "depth", "height"):
        return None
    match = re.fullmatch(
        rf"(?:请)?(?:把|将)?({'|'.join(BOX_FIELDS)})(?:改成|改为|设为|设置为)\s*({NUMBER})\s*({UNIT})?",
        source, re.I,
    )
    if not match:
        return None
    name = BOX_FIELDS[match[1]]
    if name.startswith("pitch_") and (
        name not in document.parameters or len(document.features) != 2
        or document.features[1].id != "mounting_holes" or document.features[1].type != "Hole"
        or len(document.features[1].params.positions) != 4
    ):
        return None
    unit = UNITS.get((match[3] or "").lower(), document.units)
    amount = float(match[2]) * UNIT_TO_MM[unit] / UNIT_TO_MM[document.units]
    targets = ["mounting_holes"] if name.startswith("pitch_") else [base.id]
    if name in {"width", "depth"}:
        targets.extend(feature.id for feature in document.features[1:] if feature.id == "mounting_holes")
    return EditPlan.model_validate({
        "parameters": {name: amount},
        "intents": [{"source": source, "action": "modify", "targets": targets, "parameters": [name]}],
        "planning_mode": "deterministic-incremental-edit",
    })
