"""Offline requests must keep independent, source-grounded design checks."""
import pytest

from app.application.services.cad_v2_planner import plan, plan_edit
from app.application.services.cad_v2_requirements import deterministic_requirements
from app.domain.cad_v2.compiler import apply_edits, compile_ir
from app.domain.cad_v2.errors import InfrastructureError, ParameterError, RequirementError
from app.infrastructure.cad_v2.model_gateway import ModelConfig


@pytest.mark.parametrize("symbol", ["φ", "Φ", "Ø", "ø", "⌀"])
async def test_symbolic_diameter_is_not_a_hole_count(symbol):
    prompt = f"80×50×8mm安装板，四角4个{symbol}6.5通孔，水平孔距60，垂直孔距30"
    design = await plan(prompt, "plate")
    checks = {item["kind"]: item for item in design.metadata["requirements"]["requirements"]}
    assert checks["hole_count"]["count"] == 4
    assert checks["hole_diameter"]["value"] == 6.5
    assert checks["hole_count"]["source_quote"] == f"4个{symbol}6.5通孔"


@pytest.mark.parametrize("text", ["φ6通孔", "Ø 8通孔", "孔径 6.5通孔"])
def test_diameter_alone_does_not_imply_quantity(text):
    requirements = deterministic_requirements(text).requirements
    assert not any(item.kind == "hole_count" for item in requirements)
    assert any(item.kind == "hole_diameter" for item in requirements)


PLATE = "80×50×8mm安装板，四角4个φ6通孔，"


@pytest.mark.parametrize("pair", ["孔距60×30", "孔中心距 6 cm x 30 mm", "孔距为6*3厘米"])
async def test_pitch_pair_has_two_independent_checks(pair):
    design = await plan(PLATE + pair, "plate")
    checks = design.metadata["requirements"]["requirements"]
    assert {c["axis"]: c["value"] for c in checks if c["kind"] == "hole_pitch"} == {"x": 60, "y": 30}


async def test_pitch_pair_cannot_override_explicit_pitch():
    with pytest.raises(RequirementError, match="水平孔中心距"):
        await plan(PLATE + "孔距60×30，水平孔距50", "plate")


@pytest.mark.parametrize("separator", ["，", ", ", " "])
async def test_separator_between_thickness_and_quantity(separator):
    prompt = f"安装板长80宽50厚8{separator}4个φ6通孔，居中，孔距60×30"
    design = await plan(prompt, "plate")
    assert design.parameters["height"].value == 8
    assert len(design.features[-1].params.positions) == 4


@pytest.mark.parametrize(("pitch", "axis"), [
    ("5×30", "水平"), ("60×6", "垂直"), ("74×30", "水平"), ("60×45", "垂直"),
])
async def test_reject_intersecting_or_tangent_holes_before_build(pitch, axis):
    with pytest.raises(ParameterError, match=axis):
        await plan(PLATE + "孔距" + pitch, "plate")


@pytest.mark.parametrize("phrase", ["不打孔", "不开孔", "无孔", "0个孔"])
async def test_explicit_plain_plate_has_zero_hole_check(phrase):
    design = await plan("80×50×8mm安装板，" + phrase, "plain")
    checks = design.metadata["requirements"]["requirements"]
    assert any(c["kind"] == "hole_count" and c["count"] == 0 for c in checks)
    assert [feature.type for feature in design.features] == ["Box"]


async def test_no_holes_and_positive_pattern_conflict():
    with pytest.raises(RequirementError, match="孔数量"):
        await plan(PLATE + "孔距60×30，不打孔", "plate")


@pytest.mark.parametrize("prompt", [
    "生成一个长 60 mm、宽 40 mm、高 20 mm 的长方体。",
    "长方体6×4×2厘米",
])
async def test_workbench_box_has_verified_height(prompt):
    design = await plan(prompt, "box")
    assert compile_ir(design).expected_geometry["bbox"] == [60, 40, 20]
    checks = design.metadata["requirements"]["requirements"]
    assert {c["axis"]: c["value"] for c in checks if c["kind"] == "body_dimension"} == {"x": 60, "y": 40, "z": 20}


@pytest.mark.parametrize("prompt", [
    "生成一个外径 40 mm、内径 20 mm、长度 30 mm 的空心轴套。",
    "轴套长3厘米，内径20mm，外径4cm",
])
async def test_sleeve_has_axial_bore_and_independent_envelope(prompt):
    design = await plan(prompt, "sleeve")
    compiled = compile_ir(design)
    assert compiled.expected_geometry["bbox"] == [40, 40, 30]
    assert compiled.features[1].params["diameter"] == 20
    assert all(parameter.editable for parameter in design.parameters.values())


async def test_sleeve_rejects_zero_wall_thickness():
    with pytest.raises(ParameterError, match="小于外径"):
        await plan("轴套外径40内径40长30", "sleeve")


async def test_sleeve_preserves_original_units_and_binds_bare_last_answer():
    prompt = "轴套外径4cm"
    turns = []
    for answer in ["内径2", "30mm"]:
        with pytest.raises(RequirementError) as pending:
            await plan(prompt, "sleeve", clarification=turns)
        turns.append({"question": str(pending.value), "answer": answer})
    design = await plan(prompt, "sleeve", clarification=turns)
    assert compile_ir(design).expected_geometry["bbox"] == [40, 40, 30]
    checks = {c["id"]: c for c in design.metadata["requirements"]["requirements"]}
    assert checks["bore"]["source_index"] == 1
    assert checks["length"]["source_quote"] == "30mm"
    assert checks["length"]["source_index"] == 2


async def edited(document, prompt):
    edit = await plan_edit(prompt, document)
    return apply_edits(document, **edit.apply_kwargs())


async def test_dimension_edits_recenter_holes_without_changing_pitch():
    original = await plan(PLATE + "孔距60×30", "plate")
    longer = await edited(original, "把板长改为10厘米，其他保持不变。")
    taller = await edited(longer, "把厚度改成10mm")
    result = compile_ir(taller)
    assert result.expected_geometry["bbox"] == [100, 50, 10]
    assert result.features[1].params["positions"] == [[20, 10, 0], [20, 40, 0], [80, 10, 0], [80, 40, 0]]
    assert compile_ir(original).expected_geometry["bbox"] == [80, 50, 8]


async def test_pitch_edits_update_only_the_specified_axis():
    plate = await plan(PLATE + "孔距60×30", "plate")
    first = await edited(plate, "把水平孔距改成5cm")
    assert compile_ir(first).features[1].params["positions"] == [[15, 10, 0], [15, 40, 0], [65, 10, 0], [65, 40, 0]]
    second = await edited(first, "纵向孔距设为20毫米")
    assert compile_ir(second).features[1].params["positions"] == [[15, 15, 0], [15, 35, 0], [65, 15, 0], [65, 35, 0]]


@pytest.mark.parametrize(("name", "value"), [("pitch_x", 5), ("depth", 36), ("hole_diameter", 25)])
async def test_bad_parameter_patches_are_rejected_atomically(name, value):
    plate = await plan(PLATE + "孔距60×30", "plate")
    with pytest.raises(ParameterError, match="通孔"):
        apply_edits(plate, parameters={name: value})
    assert plate.parameters[name].value != value


async def test_text_edits_cannot_publish_overlapping_holes():
    plate = await plan(PLATE + "孔距60×30", "plate")
    with pytest.raises(ParameterError, match="重叠"):
        await plan_edit("垂直孔距改为5mm", plate)


async def test_sleeve_edits_bind_to_the_correct_features():
    sleeve = await plan("外径40内径20长30轴套", "sleeve")
    changed = await edited(sleeve, "将内径改为2.5cm")
    changed = await edited(changed, "外径设为50")
    changed = await edited(changed, "长度改成45mm")
    assert compile_ir(changed).expected_geometry["bbox"] == [50, 50, 45]
    assert compile_ir(changed).features[-1].params["diameter"] == 25
    with pytest.raises(ParameterError, match="小于外径"):
        await edited(changed, "内径改为50")


async def test_relative_edits_use_the_latest_revision_and_convert_units():
    part = await plan("8×5×0.8cm安装板", "plate")
    changed = await edited(part, "加厚 2 mm")
    changed = await edited(changed, "减薄0.1厘米")
    changed = await edited(changed, "板宽减少1cm")
    assert compile_ir(changed).expected_geometry["bbox"] == pytest.approx([80, 40, 9])
    with pytest.raises(ParameterError, match="大于零"):
        await edited(changed, "减薄10mm")


async def test_multiple_dimensions_validate_only_the_final_geometry():
    plate = await plan(PLATE + "孔距60×30", "plate")
    changed = await edited(plate, "垂直孔距改为50，板宽改为70，并加厚2mm")
    assert compile_ir(changed).expected_geometry["bbox"] == [80, 70, 10]
    assert changed.parameters["pitch_y"].value == 50
    with pytest.raises(RequirementError, match="多次修改"):
        await edited(plate, "加厚2mm，厚度改成20mm")


async def test_sleeve_conflict_can_be_resolved_without_repeating_it():
    prompt = "轴套外径40、外径45、内径20、长度30"
    with pytest.raises(RequirementError, match="外径有冲突") as initial:
        await plan(prompt, "sleeve")
    question = str(initial.value)
    with pytest.raises(RequirementError, match="外径有冲突"):
        await plan(prompt, "sleeve", clarification=[{"question": question, "answer": "外径45外径50"}])
    design = await plan(prompt, "sleeve", clarification=[{"question": question, "answer": "4.5cm"}])
    assert compile_ir(design).expected_geometry["bbox"] == [45, 45, 30]


async def test_equal_offsets_remain_parametric_after_resize():
    plate = await plan(PLATE + "孔中心距相邻两边各10mm", "plate")
    checks = plate.metadata["requirements"]["requirements"]
    assert sorted(c["value"] for c in checks if c["kind"] == "hole_pitch") == [30, 60]
    assert not plate.parameters["pitch_x"].editable
    changed = await edited(plate, "板长改为100mm")
    assert compile_ir(changed).features[1].params["positions"] == [[10, 10, 0], [10, 40, 0], [90, 10, 0], [90, 40, 0]]


async def test_offset_and_conflicting_pitch_require_clarification():
    with pytest.raises(RequirementError, match="边距冲突"):
        await plan(PLATE + "距相邻两边各10mm，孔距60×20", "plate")


async def test_offset_edit_recomputes_both_derived_pitches():
    plate = await plan(PLATE + "孔中心到相邻两边各10mm", "plate")
    updated = await edited(plate, "把孔中心边距改为12mm")
    positions = compile_ir(updated).features[1].params["positions"]
    assert positions == [[12, 12, 0], [12, 38, 0], [68, 12, 0], [68, 38, 0]]
    with pytest.raises(ParameterError, match="孔中心边距"):
        await edited(updated, "水平孔距改成55")


@pytest.mark.parametrize("prompt", [
    "长80宽50厚8安装板，四角4个φ6通孔，孔距60×30",
    "安装板80×50×8mm，四角四个Ø6通孔，孔中心距6×3cm",
    "8×5×0.8厘米安装板，四角4个Φ0.6通孔，距相邻两边各1厘米",
    "80x50x8mm安装板，居中4个直径6mm通孔，水平孔距60，垂直孔距30",
    "长8cm宽50mm厚0.8cm的安装板，四角4个⌀6mm通孔，孔距60*30mm",
])
async def test_equivalent_plate_phrases_produce_the_same_geometry(prompt):
    design = compile_ir(await plan(prompt, "plate"))
    assert design.expected_geometry["bbox"] == [80, 50, 8]
    holes = design.features[-1].params
    assert holes["diameter"] == 6 and holes["through"]
    assert holes["positions"] == [[10, 10, 0], [10, 40, 0], [70, 10, 0], [70, 40, 0]]


@pytest.mark.parametrize("prompt", [
    "外径40内径20长30的轴套，带键槽",
    "60×40×20长方体，所有边倒圆角",
    PLATE + "孔距60×30，另加两条加强筋",
])
async def test_extra_features_are_never_silently_stripped(prompt, monkeypatch):
    offline = ModelConfig(api_key="", base_url="", model="")
    monkeypatch.setattr(ModelConfig, "from_env", lambda *args: offline)
    with pytest.raises(InfrastructureError, match="CAD_V2_API_KEY"):
        await plan(prompt, "complex")
