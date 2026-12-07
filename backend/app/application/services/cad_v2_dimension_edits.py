"""Fully matched dimension changes for known parametric designs."""
from __future__ import annotations

import re

from app.application.services.cad_v2_dimensions import NUMBER, UNIT, UNITS
from app.application.services.cad_v2_sleeve import FIELDS as SLEEVE_FIELDS
from app.domain.cad_v2.compiler import UNIT_TO_MM
from app.domain.cad_v2.editing import EditPlan
from app.domain.cad_v2.errors import ParameterError, RequirementError
from app.domain.cad_v2.models import CADDocumentIR


BOX_FIELDS = {
    "长度": "width", "板长": "width", "宽度": "depth", "板宽": "depth",
    "高度": "height", "厚度": "height", "板厚": "height",
    "水平孔距": "pitch_x", "横向孔距": "pitch_x", "水平孔中心距": "pitch_x",
    "垂直孔距": "pitch_y", "纵向孔距": "pitch_y", "垂直孔中心距": "pitch_y",
    "孔中心边距": "edge_offset",
}


def _fields(document: CADDocumentIR) -> dict[str, str]:
    if document.assembly or not document.features:
        return {}
    mode = document.metadata.get("planning_mode")
    base = document.features[0]
    if mode == "deterministic-sleeve" and base.type == "Cylinder" and len(document.features) == 2:
        bore = document.features[1]
        if (base.params.radius == "outer_diameter/2" and base.params.height == "length"
                and bore.type == "Hole" and bore.params.diameter == "inner_diameter"):
            return SLEEVE_FIELDS
    if mode == "deterministic-explicit-plate" and base.type == "Box":
        if (base.params.width, base.params.depth, base.params.height) == ("width", "depth", "height"):
            return BOX_FIELDS
    return {}


def _change(source: str, document: CADDocumentIR, fields: dict[str, str]):
    base = document.features[0]
    match = re.fullmatch(
        rf"(?:请)?(?:把|将)?(?:(?P<field>{'|'.join(fields)})(?P<op>改成|改为|设为|设置为|增加|减少)"
        rf"|(?P<thickness>加厚|减薄))\s*(?P<amount>{NUMBER})\s*(?P<unit>{UNIT})?",
        source, re.I,
    )
    if not match:
        return None
    name = fields.get(match["field"] or "厚度")
    if name is None or name not in document.parameters:
        return None
    pattern_dimension = name in {"pitch_x", "pitch_y", "edge_offset"}
    if pattern_dimension and (
        len(document.features) != 2
        or document.features[1].id != "mounting_holes" or document.features[1].type != "Hole"
        or len(document.features[1].params.positions) != 4
    ):
        return None
    if name.startswith("pitch_") and "edge_offset" in document.parameters and document.parameters[name].expression:
        raise ParameterError("孔距由孔中心边距计算，请修改孔中心边距或板的尺寸")
    unit = UNITS.get((match["unit"] or "").lower(), document.units)
    amount = float(match["amount"]) * UNIT_TO_MM[unit] / UNIT_TO_MM[document.units]
    operation = match["op"] or match["thickness"]
    if operation in ("增加", "减少", "加厚", "减薄"):
        current = document.parameters[name].value
        if current is None:
            return None
        amount = current + amount if operation in ("增加", "加厚") else current - amount
    if amount <= 0:
        raise ParameterError("修改后的尺寸必须大于零")
    targets = [document.features[1].id] if pattern_dimension or name == "inner_diameter" else [base.id]
    if name in {"width", "depth"}:
        targets.extend(feature.id for feature in document.features[1:] if feature.id == "mounting_holes")
    return name, amount, targets


def dimension_edit(clauses: list[str], document: CADDocumentIR) -> EditPlan | None:
    fields = _fields(document)
    if not fields or not clauses:
        return None
    parameters = {}
    intents = []
    for clause in clauses:
        for part in re.split(r"[，,、]", clause):
            source = re.sub(r"^(?:并且|然后|并|再)", "", part.strip()).strip()
            change = _change(source, document, fields)
            if change is None:
                return None
            name, amount, targets = change
            if name in parameters:
                raise RequirementError("同一个尺寸被多次修改，请明确最终值")
            parameters[name] = amount
            intents.append({"source": source, "action": "modify", "targets": targets, "parameters": [name]})
    return EditPlan.model_validate({
        "parameters": parameters, "intents": intents, "planning_mode": "deterministic-incremental-edit",
    })
