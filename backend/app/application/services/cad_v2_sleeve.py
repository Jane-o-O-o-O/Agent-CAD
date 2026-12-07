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


def plan_sleeve(
    prompt: str, document_id: str, clarification: list[dict[str, str]] | None = None,
) -> tuple[CADDocumentIR, RequirementSet] | None:
    if "轴套" not in prompt:
        return None
    remaining = DIMENSION.sub("", prompt)
    if not re.fullmatch(r"(?:请|生成|创建|制作|做|一个|的|和|[，、,。\s])*(?:空心)?轴套[，、,。\s]*", remaining):
        return None

    turns = clarification or []
    measures = [(0, match, match.group().strip()) for match in DIMENSION.finditer(prompt)]
    initial_units = {UNITS[m[3].lower()] for _, m, _ in measures if m[3]}
    default_unit = next(iter(initial_units)) if len(initial_units) == 1 else "mm"
    for index, turn in enumerate(turns, 1):
        answer = turn["answer"].strip()
        asked = [label for label in FIELDS if label in turn["question"]]
        if len(asked) == 1 and re.fullmatch(rf"{NUMBER}\s*{UNIT}?", answer, re.I):
            measures.append((index, DIMENSION.fullmatch(asked[0] + answer), answer))
        elif re.fullmatch(r"[，、,。\s和]*", DIMENSION.sub("", answer)):
            measures.extend((index, m, m.group().strip()) for m in DIMENSION.finditer(answer))
        else:
            return None
    units = {UNITS.get((m[3] or "").lower(), default_unit) for _, m, _ in measures}
    unit = next(iter(units)) if len(units) == 1 else "mm"
    values = {}
    quotes = {}
    conflicts = set()
    for index, match, quote in measures:
        label = "长度" if match[1] == "长" else match[1]
        source_unit = UNITS.get((match[3] or "").lower(), default_unit)
        amount = float(match[2]) * UNIT_TO_MM[source_unit]
        if index and label in turns[index - 1]["question"] and quotes.get(label, (None,))[0] != index:
            conflicts.discard(label)
        elif label in values and abs(values[label] - amount) > 1e-8:
            conflicts.add(label)
        values[label] = amount
        quotes[label] = (index, quote)
    if conflicts:
        labels = [label for label in FIELDS if label in conflicts]
        raise RequirementError("轴套" + "、".join(labels) + "有冲突，请明确最终尺寸",
                               details={"missing": [FIELDS[k] for k in labels]})
    missing = [label for label in FIELDS if label not in values]
    if missing:
        raise RequirementError("请补充轴套的" + "、".join(missing), details={"missing": [FIELDS[k] for k in missing]})
    if not 0 < values["内径"] < values["外径"] or values["长度"] <= 0:
        raise ParameterError("轴套内径必须大于零且小于外径，长度必须大于零")

    def check(name, label, kind, **fields):
        index, quote = quotes[label]
        return GeometryRequirement(id=name, kind=kind, source_index=index, source_quote=quote, **fields)

    requirements = RequirementSet(raw_request=prompt, answers=[t["answer"] for t in turns], requirements=[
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
        "metadata": {"prompt": prompt, "clarification": turns, "planning_mode": "deterministic-sleeve"},
    })
    return design, requirements
