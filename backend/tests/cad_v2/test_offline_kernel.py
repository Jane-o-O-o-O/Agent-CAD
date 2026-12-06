"""Exercise workbench inputs through the real CAD engine and STEP reader."""
import math

import pytest
from build123d import import_step

from app.application.services.cad_v2_planner import plan, plan_edit
from app.domain.cad_v2.compiler import apply_edits, compile_ir
from app.domain.cad_v2.requirements import RequirementSet, require_coverage
from app.infrastructure.cad_v2.backend import Build123dBackend


@pytest.mark.parametrize(("prompt", "edit", "size", "volume", "bore_count"), [
    (
        "生成一块长 80 mm、宽 50 mm、厚 8 mm 的安装板，在四角开四个直径 6 mm 的通孔，孔中心的水平距离为 60 mm，垂直距离为 30 mm。",
        "加厚2mm，水平孔距改为50mm", (80, 50, 10), (80 * 50 - 4 * math.pi * 3**2) * 10, 4,
    ),
    (
        "生成一个外径 40 mm、内径 20 mm、长度 30 mm 的空心轴套。",
        "外径改成5cm，内径设为24", (50, 50, 30), math.pi * (25**2 - 12**2) * 30, 1,
    ),
    (
        "生成一个长 60 mm、宽 40 mm、高 20 mm 的长方体。",
        "长度增加10，宽度改为30", (70, 30, 20), 70 * 30 * 20, 0,
    ),
])
async def test_offline_create_edit_and_step_reimport(tmp_path, monkeypatch, prompt, edit, size, volume, bore_count):
    monkeypatch.setattr(
        "app.application.services.cad_v2_planner.ModelConfig.from_env",
        lambda *args: pytest.fail("Workbench examples must run offline"),
    )
    engine = Build123dBackend()
    design = await plan(prompt, "demo")
    compiled = compile_ir(design)
    initial = engine.build(compiled)
    assert engine.validate(initial)["status"] == "passed"
    requirements = RequirementSet.model_validate(design.metadata["requirements"])
    require_coverage(requirements, compiled, geometry=initial.geometry)

    patch = await plan_edit(edit, design)
    changed = apply_edits(design, **patch.apply_kwargs())
    result = engine.build(compile_ir(changed))
    validation = engine.validate(result)
    assert validation["status"] == "passed"
    assert sum(c["name"].endswith(".through") and c["name"].startswith("expected_hole.")
               for c in validation["checks"]) == bore_count
    engine.export(result, tmp_path)
    restored = import_step(tmp_path / "model.step")
    assert restored.is_valid and len(restored.solids()) == 1
    assert tuple(restored.bounding_box().size) == pytest.approx(size, abs=1e-5)
    assert restored.volume == pytest.approx(volume, abs=1e-5)
