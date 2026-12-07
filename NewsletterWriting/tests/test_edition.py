import json

from editorial.config import EditorialConfig
from editorial.edition import assemble_newsletter, lookback_dates
from editorial.prompts import load_prompts, render


def test_lookback_dates_are_the_days_before_the_job():
    assert lookback_dates("2026-12-03", 3) == ["2026-12-02", "2026-12-01", "2026-11-30"]
    assert lookback_dates("2026-12-03", 0) == []


def test_missing_writing_style_is_blank(tmp_path):
    path = tmp_path / "readers.json"
    path.write_text(
        json.dumps([{"email": "a@example.com", "topics": ["technology"]}]),
        encoding="utf-8",
    )
    readers = EditorialConfig(readers_path=str(path)).load_readers()
    assert readers[0]["writing_style"] == ""


def test_joint_plan_prompt_fills_past_context():
    config = EditorialConfig(past_days=3)
    values = config.prompt_values(["technology"])
    values.update(
        {
            "past_days": config.past_days,
            "cluster_input": "today",
            "past_cluster_input": "past clusters",
            "past_main_sections": "past main",
            "past_headlines": "past headlines",
            "past_stories": "past stories",
            "candidates_json": "[]",
        }
    )
    prompts = load_prompts("newsletter")
    rendered = render(prompts["plan"]["system"], values) + render(prompts["plan"]["user"], values)
    rendered += render(prompts["select"]["system"], values) + render(prompts["select"]["user"], values)
    assert "previous 3 days" in rendered
    assert "past clusters" in rendered
    assert "{" not in rendered


def test_review_prompts_only_see_the_draft():
    config = EditorialConfig()
    values = config.prompt_values(["technology"])
    values["writing_style"] = "witty"
    values["draft_section"] = "Title: Draft\n\nBody"
    for name in ("main_section_review", "headlines_review", "stories_to_watch_review"):
        step = load_prompts(name)["review_revise"]
        rendered = render(step["system"], values) + render(step["user"], values)
        assert "Title: Draft" in rendered
        assert "cluster_input" not in rendered
        assert "reporting_material" not in rendered
        assert "{" not in rendered


def test_assemble_keeps_reviewed_text_for_email():
    reader = {"email": "a@example.com", "topics": ["technology"], "writing_style": "witty"}
    planned = {
        "main_sections": [{"section_title": "candidate"}],
        "headlines": [{"headline": "h"}],
        "stories_to_watch": [{"headline": "s"}],
    }
    newsletter = assemble_newsletter(
        reader,
        planned,
        {"title": "draft", "body": "draft body", "selected_plan": {"section_title": "picked"}, "reason": "why"},
        {"title": "reviewed", "body": "reviewed body"},
        {"headlines": [], "reason": "headlines"},
        {"headlines": [{"headline": "kept", "details": "clean"}]},
        {"stories_to_watch": [], "reason": "stories"},
        {"stories_to_watch": [{"headline": "watch", "watch_for": "next"}]},
    )
    assert newsletter["main_section"]["title"] == "reviewed"
    assert newsletter["main_section"]["selected_plan"]["section_title"] == "picked"
    assert newsletter["headlines"]["headlines"][0]["headline"] == "kept"
    assert newsletter["stories_to_watch"]["stories_to_watch"][0]["watch_for"] == "next"
    assert newsletter["writing_style"] == "witty"
    assert newsletter["main_section_candidate_plans"] == planned["main_sections"]
