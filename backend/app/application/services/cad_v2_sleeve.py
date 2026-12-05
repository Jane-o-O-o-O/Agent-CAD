"""Plan explicitly dimensioned cylindrical sleeves with an axial through bore."""
from __future__ import annotations

import re

from app.application.services.cad_v2_dimensions import NUMBER, UNIT, UNITS
from app.domain.cad_v2.compiler import UNIT_TO_MM
from app.domain.cad_v2.errors import ParameterError, RequirementError
from app.domain.cad_v2.models import CADDocumentIR
from app.domain.cad_v2.requirements import GeometryRequirement, RequirementSet


FIELDS = {"外径": "outer_diameter", "内径": "inner_diameter", "长度": "length"}
DIMENSION = re.compile(rf"(外径|内径|长度?)\s*(?:为|是|=)?\s*({NUMBER})\s*({UNIT})?", re.I)


def plan_sleeve(prompt: str, document_id: str) -> tuple[CADDocumentIR, RequirementSet] | None:
    body = re.search("空心轴套|轴套", prompt)
    if not body:
        return None
    remaining = DIMENSION.sub("", prompt)
    if not re.fullmatch(r"(?:请|生成|创建|制作|做|一个|的|和|[，、,。\s])*(?:空心)?轴套[，、,。\s]*", remaining):
        return None

    measures = list(DIMENSION.finditer(prompt))
    units = {UNITS[m[3].lower()] for m in measures if m[3]}
    unit = next(iter(units)) if len(units) == 1 else "mm"
    values = {}
    quotes = {}
    for match in measures:
        label = "长度" if match[1] == "长" else match[1]
        source_unit = UNITS.get((match[3] or "").lower(), unit)
        amount = float(match[2]) * UNIT_TO_MM[source_unit]
        if label in values and abs(values[label] - amount) > 1e-8:
            raise RequirementError(f"轴套{label}有冲突，请明确最终尺寸")
        values[label] = amount
        quotes[label] = match.group().strip()
    missing = [label for label in FIELDS if label not in values]
    if missing:
        raise RequirementError("请补充轴套的" + "、".join(missing), details={"missing": [FIELDS[k] for k in missing]})
    if not 0 < values["内径"] < values["外径"] or values["长度"] <= 0:
        raise ParameterError("轴套内径必须大于零且小于外径，长度必须大于零")

    def check(name, label, kind, **fields):
        return GeometryRequirement(id=name, kind=kind, source_quote=quotes[label], **fields)

    requirements = RequirementSet(raw_request=prompt, answers=[], requirements=[
        check("outer", "外径", "feature_dimension", feature_type="Cylinder", parameter="radius", value=values["外径"] / 2),
        check("length", "长度", "body_dimension", axis="z", value=values["长度"]),
        check("bore", "内径", "hole_diameter", value=values["内径"]),
        check("through", "内径", "hole_through", through=True),
        check("count", "内径", "hole_count", count=1),
    ])
    hole = {"diameter": "inner_diameter", "positions": [[0, 0, 0]], "through": True}
    design = CADDocumentIR.model_validate({
        "document_id": document_id, "units": unit,
        "parameters": {
            key: {"value": values[label] / UNIT_TO_MM[unit], "label": label, "kind": "length", "editable": True}
            for label, key in FIELDS.items()
        },
        "features": [
            {"id": "body", "type": "Cylinder", "params": {"radius": "outer_diameter/2", "height": "length"}},
            {"id": "bore", "type": "Hole", "inputs": ["body"], "params": hole},
        ],
        "output_feature": "bore",
        "expected_geometry": {
            "bbox": ["outer_diameter", "outer_diameter", "length"], "solids": 1,
            "holes": [{"feature_id": "bore", **hole}],
            "volume": "pi*(outer_diameter**2-inner_diameter**2)*length/4",
        },
        "metadata": {"prompt": prompt, "planning_mode": "deterministic-sleeve"},
    })
    return design, requirements
