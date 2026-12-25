from orquestador import design, prompts, screen_contract
from orquestador.profile import Component, Design, ProjectProfile


def test_plan_respects_project_axe_policy_without_inventing_a_route(tmp_path):
    profile = ProjectProfile(name="demo", slug="demo", root=str(tmp_path), architecture="monolito",
                             components=[Component(name="web", kind="frontend", path=".")],
                             design=Design(source="proto", ref="v1", paths=["captures"], screen_pattern=r"SCR-\d+"))
    ref = design.Reference(tmp_path, "v1", "abc", {"SCR-1": design.Screen("SCR-1", images=["ref.png"])})
    case = {"id": "SCR-1", "route": "/list", "state": "lista", "widths": [360, 1440], "axe": False}
    assert screen_contract.validate({"screens": [case]}, profile, ref) == []
    assert "faltan la ruta" in screen_contract.validate({"screens": ["SCR-1"]}, profile, ref)[0]
    assert "ruta local" in screen_contract.validate({"screens": [{**case, "route": "//wrong"}]}, profile, ref)[0]
    assert "exige accesibilidad automática" not in prompts.quality_rules("e2e", profile)
    profile.quality.require_axe = True
    assert "exige axe" in screen_contract.validate({"screens": [case]}, profile, ref)[0]
    assert "exige accesibilidad automática" in prompts.quality_rules("e2e", profile)
