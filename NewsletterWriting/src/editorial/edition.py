"""One plan and one select for the whole newsletter, then independent write and review."""

from __future__ import annotations

import json
from datetime import date, timedelta

from botocore.exceptions import ClientError

from editorial.main_section import WRITE_SCHEMA
from editorial.prompts import (
    articles_for_clusters,
    as_cluster_id,
    cluster_id,
    cluster_input,
    format_articles,
    load_prompts,
    render,
)
from editorial.ranking import top_clusters_by_story_score, top_clusters_for_reader
from editorial.s3 import load_persisted, make_s3_client, newsletter_object_key, read_jsonl_object

_MISSING = {"NoSuchKey", "404", "NotFound"}


def lookback_dates(job_date: str, past_days: int) -> list[str]:
    day = date.fromisoformat(job_date)
    count = max(0, int(past_days))
    return [(day - timedelta(days=offset)).isoformat() for offset in range(1, count + 1)]


def load_day(config, day: str, s3=None) -> dict:
    """Load one date. A missing lookback day is empty context, not a failed job."""
    s3 = s3 or make_s3_client(config)
    previous = config.job_date
    config.job_date = day
    try:
        try:
            loaded = load_persisted(config, s3)
        except FileNotFoundError as exc:
            print(f"date={day}: {exc}")
            return {"job_date": day, "error": str(exc), "articles": [], "clusters": []}
    finally:
        config.job_date = previous
    if loaded["job_date"] != day:
        raise RuntimeError(f"Loaded {loaded['job_date']} while requesting {day}")
    return loaded


def score_day(day: dict, topics: list[str], config) -> dict:
    if day.get("error"):
        day["top_clusters"] = []
        day["reader_clusters"] = []
        return day
    day["top_clusters"] = top_clusters_by_story_score(day["clusters"], config.top_n_by_story)
    day["reader_clusters"] = top_clusters_for_reader(
        day["top_clusters"], topics, config.top_n_by_reader, day["articles"]
    )
    print(
        f"date={day['job_date']}: story clusters={len(day['top_clusters'])} "
        f"reader clusters={len(day['reader_clusters'])}"
    )
    return day


def _relevance_schema() -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "matched_interests": {"type": "array", "items": {"type": "string"}},
            "relevance_type": {
                "type": "string",
                "enum": ["DIRECT", "ADJACENT", "BROADER_IMPLICATION", "LIMITED"],
            },
            "personalized_angle": {"type": "string"},
            "reader_value": {"type": "string"},
            "strength": {"type": "integer"},
        },
        "required": [
            "matched_interests",
            "relevance_type",
            "personalized_angle",
            "reader_value",
            "strength",
        ],
    }


def plan_schema(config) -> dict:
    section = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "section_title": {"type": "string"},
            "clusters": {"type": "array", "items": {"type": "string"}},
            "editorial_theme": {"type": "string"},
            "reader_relevance": _relevance_schema(),
            "questions": {"type": "string"},
            "editorial_priority": {"type": "string"},
            "cluster_support": {"type": "integer"},
        },
        "required": [
            "section_title",
            "clusters",
            "editorial_theme",
            "reader_relevance",
            "questions",
            "editorial_priority",
            "cluster_support",
        ],
    }
    omitted = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "narrative": {"type": "string"},
            "clusters": {"type": "array", "items": {"type": "string"}},
            "reason": {"type": "string"},
        },
        "required": ["narrative", "clusters", "reason"],
    }
    headline = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "cluster_id": {"type": "string"},
            "headline": {"type": "string"},
            "angle": {"type": "string"},
        },
        "required": ["cluster_id", "headline", "angle"],
    }
    story = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "cluster_id": {"type": "string"},
            "headline": {"type": "string"},
            "watch_for": {"type": "string"},
            "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        },
        "required": ["cluster_id", "headline", "watch_for", "confidence"],
    }
    n_main = config.n_section_plans
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "main_sections": {
                "type": "array",
                "minItems": n_main,
                "maxItems": n_main,
                "items": section,
            },
            "omitted_major_narratives": {"type": "array", "items": omitted},
            "headlines": {
                "type": "array",
                "minItems": config.n_headlines,
                "maxItems": config.n_headlines_plan_max,
                "items": headline,
            },
            "stories_to_watch": {
                "type": "array",
                "minItems": config.n_stories_to_watch,
                "maxItems": config.n_stories_plan_max,
                "items": story,
            },
        },
        "required": [
            "main_sections",
            "omitted_major_narratives",
            "headlines",
            "stories_to_watch",
        ],
    }


def select_schema(config) -> dict:
    def indices(k: int) -> dict:
        return {
            "type": "array",
            "minItems": k,
            "maxItems": k,
            "items": {"type": "integer"},
        }

    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "main_section_index": {"type": "integer"},
            "headline_indices": indices(config.n_headlines),
            "story_indices": indices(config.n_stories_to_watch),
            "reason": {"type": "string"},
        },
        "required": [
            "main_section_index",
            "headline_indices",
            "story_indices",
            "reason",
        ],
    }


def _complete(llm, config, label: str, model, **kwargs):
    chosen = str(model or "").strip() or config.editorial_model
    print(f"{label} model: {chosen}")
    return llm.complete(**kwargs, model=chosen)


def _prompt_step(name: str, key: str) -> dict:
    step = load_prompts(name).get(key)
    if not step or "system" not in step or "user" not in step:
        raise RuntimeError(f"{name}.yaml is missing {key}")
    return step


def _values(config, reader_topics, past_days, context, writing_style=""):
    values = config.prompt_values(reader_topics)
    values.update(
        {
            "past_days": past_days,
            "writing_style": writing_style or "",
            "cluster_input": context["cluster_input"],
            "past_cluster_input": context["past_cluster_input"],
            "past_main_sections": context["past_main_sections"],
            "past_headlines": context["past_headlines"],
            "past_stories": context["past_stories"],
        }
    )
    return values


def _day_block(day: str, label: str, body: str) -> str:
    return (
        f"================ {label} {day} ================\n\n"
        f"{body}\n\n"
        f"================ END {label} {day} ================"
    )


def format_past_clusters(past_days: list[dict]) -> str:
    blocks = []
    for day in past_days:
        job_date = day["job_date"]
        if day.get("error"):
            body = "No clusters loaded for this date."
        elif not day.get("reader_clusters"):
            body = "No reader clusters for this date."
        else:
            body = cluster_input(day["reader_clusters"])
        blocks.append(_day_block(job_date, "PAST DAY", body))
    return "\n\n".join(blocks) if blocks else "No past days were requested."


def _item_text(items: list[dict], fields: tuple[str, ...]) -> str:
    if not items:
        return "No saved items for this reader on this date."
    return "\n\n".join(
        json.dumps({field: item.get(field) for field in fields}, ensure_ascii=False)
        for item in items
    )


def format_past_main_sections(past_days: list[dict]) -> str:
    blocks = []
    for day in past_days:
        saved = (day.get("saved_newsletter") or {}).get("main_section")
        if not saved:
            body = "No saved main section for this reader on this date."
        else:
            body = f"Title: {saved.get('title') or ''}\n\n{saved.get('body') or ''}"
        blocks.append(_day_block(day["job_date"], "SAVED MAIN SECTION", body))
    return "\n\n".join(blocks) if blocks else "No past days were requested."


def format_past_items(past_days: list[dict], key: str, label: str, fields: tuple[str, ...]) -> str:
    blocks = []
    for day in past_days:
        items = (day.get("saved_newsletter") or {}).get(key) or []
        blocks.append(_day_block(day["job_date"], label, _item_text(items, fields)))
    return "\n\n".join(blocks) if blocks else "No past days were requested."


def load_saved_newsletter(s3, config, job_date: str, email: str) -> dict:
    key = newsletter_object_key(job_date, email)
    empty = {"main_section": None, "headlines": [], "stories_to_watch": []}
    try:
        rows = read_jsonl_object(s3, config.newsletters_s3_bucket, key)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in _MISSING:
            print(f"date={job_date}: no newsletter at s3://{config.newsletters_s3_bucket}/{key}")
            return empty
        raise
    if not rows:
        print(f"date={job_date}: newsletter file is empty")
        return empty
    row = rows[0]
    main = row.get("main_section") or {}
    title = main.get("title") or ""
    body = main.get("body") or ""
    headlines = (row.get("headlines") or {}).get("headlines") or []
    stories = (row.get("stories_to_watch") or {}).get("stories_to_watch") or []
    saved_main = {"title": title, "body": body} if str(title).strip() or str(body).strip() else None
    print(
        f"date={job_date}: main={bool(saved_main)} headlines={len(headlines)} "
        f"stories={len(stories)}"
    )
    return {
        "main_section": saved_main,
        "headlines": headlines,
        "stories_to_watch": stories,
    }


def build_newsletter_context(days_by_date, date, past_day_names, email, s3, config) -> dict:
    day = days_by_date[date]
    clusters = day.get("reader_clusters") or []
    if day.get("error") or not clusters:
        raise RuntimeError(f"{date} has no reader clusters")
    past_days = [days_by_date[name] for name in past_day_names]
    for past in past_days:
        if past.get("error"):
            past["saved_newsletter"] = {
                "main_section": None,
                "headlines": [],
                "stories_to_watch": [],
            }
            print(f"date={past['job_date']}: skipped, inputs were not loaded")
            continue
        past["saved_newsletter"] = load_saved_newsletter(s3, config, past["job_date"], email)
    return {
        "articles": day["articles"],
        "valid_ids": {cluster_id(cluster) for cluster in clusters},
        "cluster_input": cluster_input(clusters),
        "past_cluster_input": format_past_clusters(past_days),
        "past_main_sections": format_past_main_sections(past_days),
        "past_headlines": format_past_items(
            past_days,
            "headlines",
            "SAVED HEADLINES",
            ("headline", "angle", "details"),
        ),
        "past_stories": format_past_items(
            past_days,
            "stories_to_watch",
            "SAVED STORIES TO WATCH",
            ("headline", "watch_for", "confidence", "details"),
        ),
    }


def _require_ids(ids, valid_ids, label: str):
    unknown = [item for item in ids if item not in valid_ids]
    if unknown:
        raise ValueError(f"{label} uses cluster IDs outside today's reader clusters: {unknown}")
    if not ids:
        raise ValueError(f"{label} has no cluster IDs")


def _normalize_plan(planned: dict, valid_ids: set) -> None:
    for plan in planned["main_sections"]:
        plan["clusters"] = [as_cluster_id(cid) for cid in plan["clusters"]]
        _require_ids(plan["clusters"], valid_ids, f"Main candidate {plan.get('section_title')!r}")
    for item in planned["headlines"]:
        item["cluster_id"] = as_cluster_id(item["cluster_id"])
        _require_ids([item["cluster_id"]], valid_ids, f"Headline {item.get('headline')!r}")
    for item in planned["stories_to_watch"]:
        item["cluster_id"] = as_cluster_id(item["cluster_id"])
        _require_ids([item["cluster_id"]], valid_ids, f"Story {item.get('headline')!r}")
    for omitted in planned.get("omitted_major_narratives") or []:
        omitted["clusters"] = [as_cluster_id(cid) for cid in omitted.get("clusters") or []]


def _cluster_owners(planned: dict) -> dict:
    owners: dict = {}

    def add(cid, label: str):
        owners.setdefault(cid, []).append(label)

    for index, plan in enumerate(planned["main_sections"]):
        for cid in plan["clusters"]:
            add(cid, f"main[{index}]")
    for index, item in enumerate(planned["headlines"]):
        add(item["cluster_id"], f"headline[{index}]")
    for index, item in enumerate(planned["stories_to_watch"]):
        add(item["cluster_id"], f"story[{index}]")
    return {cid: labels for cid, labels in owners.items() if len(labels) > 1}


def _print_plan(planned: dict) -> None:
    print(f"Main-section candidates: {len(planned['main_sections'])}")
    for index, plan in enumerate(planned["main_sections"]):
        print(f"  [{index}] {plan.get('section_title')} clusters={plan.get('clusters')}")
    print(f"Headline candidates: {len(planned['headlines'])}")
    for index, item in enumerate(planned["headlines"]):
        print(f"  [{index}] {item.get('headline')} cluster={item.get('cluster_id')}")
    print(f"Story candidates: {len(planned['stories_to_watch'])}")
    for index, item in enumerate(planned["stories_to_watch"]):
        print(f"  [{index}] {item.get('headline')} cluster={item.get('cluster_id')}")
    print(f"Omitted narratives: {len(planned.get('omitted_major_narratives') or [])}")
    shared = _cluster_owners(planned)
    if shared:
        print("Candidate lists share cluster IDs:")
        for cid, labels in shared.items():
            print(f"  {cid}: {', '.join(labels)}")


def plan_newsletter(llm, config, reader_topics, past_days, context, model=None) -> dict:
    prompts = load_prompts("newsletter")
    values = _values(config, reader_topics, past_days, context)
    planned = _complete(
        llm,
        config,
        "plan",
        model,
        instructions=render(prompts["plan"]["system"], values),
        user=render(prompts["plan"]["user"], values),
        schema=plan_schema(config),
        schema_name="newsletter_plan",
    )
    _normalize_plan(planned, context["valid_ids"])
    _print_plan(planned)
    return planned


def _indices(raw, expected: int, size: int, label: str) -> list[int]:
    indices = [int(item) for item in raw]
    if len(indices) != expected:
        raise ValueError(f"{label} selected {len(indices)} items; expected {expected}")
    if len(set(indices)) != len(indices):
        raise ValueError(f"{label} repeats an index: {indices}")
    if any(index < 0 or index >= size for index in indices):
        raise ValueError(f"{label} index is outside the candidate list: {indices}")
    return indices


def select_newsletter(llm, config, reader_topics, past_days, context, planned, model=None) -> dict:
    prompts = load_prompts("newsletter")
    values = _values(config, reader_topics, past_days, context)
    candidates = {
        "main_sections": [
            {"index": index, **plan} for index, plan in enumerate(planned["main_sections"])
        ],
        "headlines": [
            {"index": index, **item} for index, item in enumerate(planned["headlines"])
        ],
        "stories_to_watch": [
            {"index": index, **item} for index, item in enumerate(planned["stories_to_watch"])
        ],
        "omitted_major_narratives": planned.get("omitted_major_narratives") or [],
    }
    chosen = _complete(
        llm,
        config,
        "select",
        model,
        instructions=render(prompts["select"]["system"], values),
        user=render(
            prompts["select"]["user"],
            {**values, "candidates_json": json.dumps(candidates, ensure_ascii=False, indent=2)},
        ),
        schema=select_schema(config),
        schema_name="newsletter_selection",
    )
    main_index = int(chosen["main_section_index"])
    if main_index < 0 or main_index >= len(planned["main_sections"]):
        raise ValueError(f"Main-section index is outside the candidate list: {main_index}")
    headline_indices = _indices(
        chosen["headline_indices"], config.n_headlines, len(planned["headlines"]), "Headlines"
    )
    story_indices = _indices(
        chosen["story_indices"],
        config.n_stories_to_watch,
        len(planned["stories_to_watch"]),
        "Stories to watch",
    )
    plan = planned["main_sections"][main_index]
    headlines = [planned["headlines"][index] for index in headline_indices]
    stories = [planned["stories_to_watch"][index] for index in story_indices]
    print("Reason:", chosen["reason"])
    print(f"Main section [{main_index}]: {plan.get('section_title')} clusters={plan.get('clusters')}")
    for index, item in enumerate(planned["headlines"]):
        mark = "picked" if index in headline_indices else "not picked"
        print(f"  [{mark}] headline {index}: {item.get('headline')} cluster={item.get('cluster_id')}")
    for index, item in enumerate(planned["stories_to_watch"]):
        mark = "picked" if index in story_indices else "not picked"
        print(f"  [{mark}] story {index}: {item.get('headline')} cluster={item.get('cluster_id')}")
    return {
        "reason": chosen["reason"],
        "main_section": plan,
        "headlines": headlines,
        "stories_to_watch": stories,
        "main_section_index": main_index,
        "headline_indices": headline_indices,
        "story_indices": story_indices,
        "candidate_main_sections": planned["main_sections"],
        "candidate_headlines": planned["headlines"],
        "candidate_stories": planned["stories_to_watch"],
        "omitted_major_narratives": planned.get("omitted_major_narratives") or [],
    }


def _article_block(texts: list[str]) -> str:
    return "\n\n".join(
        f"---------------- ARTICLE {index + 1} ----------------\n\n{text}\n\n"
        f"---------------- END ARTICLE {index + 1} ----------------"
        for index, text in enumerate(texts)
    )


def _reporting_blocks(items, articles, label: str, fields: tuple[str, ...]) -> str:
    blocks = []
    for index, item in enumerate(items):
        texts = articles_for_clusters(articles, [item["cluster_id"]])
        if not texts:
            raise ValueError(f"No articles for cluster {item['cluster_id']}")
        lines = [f"CLUSTER ID:\n{item['cluster_id']}"]
        for field in fields:
            lines.append(f"{field.upper().replace('_', ' ')}:\n{item.get(field)}")
        lines.append(f"REPORTING MATERIAL:\n{_article_block(texts)}")
        body = "\n\n".join(lines)
        blocks.append(
            f"================ {label} {index + 1} ================\n\n{body}\n\n"
            f"================ END {label} {index + 1} ================"
        )
    return "\n\n".join(blocks)


def write_main_section(llm, config, reader_topics, past_days, writing_style, context, selection, model=None):
    step = _prompt_step("main_section", "write")
    plan = selection["main_section"]
    texts = articles_for_clusters(context["articles"], plan["clusters"])
    if not texts:
        raise ValueError(f"No articles for clusters {plan['clusters']}")
    values = _values(config, reader_topics, past_days, context, writing_style)
    values["past_sections"] = context["past_main_sections"]
    written = _complete(
        llm,
        config,
        "main-section write",
        model,
        instructions=render(step["system"], values),
        user=render(
            step["user"],
            {
                **values,
                "section_context": json.dumps(plan, ensure_ascii=False, indent=2),
                "reporting_material": format_articles(texts),
            },
        ),
        schema=WRITE_SCHEMA,
        schema_name="newsletter_section",
    )
    print(written.get("title"))
    print(written.get("body"))
    return {**written, "selected_plan": plan, "reason": selection["reason"]}


def write_headlines(llm, config, reader_topics, past_days, writing_style, context, selection, model=None):
    from editorial.headlines import _write_schema

    step = _prompt_step("headlines", "write")
    values = _values(config, reader_topics, past_days, context, writing_style)
    values["past_sections"] = context["past_headlines"]
    written = _complete(
        llm,
        config,
        "headlines write",
        model,
        instructions=render(step["system"], values),
        user=render(
            step["user"],
            {
                **values,
                "reporting_material": _reporting_blocks(
                    selection["headlines"],
                    context["articles"],
                    "HEADLINE",
                    ("headline", "angle"),
                ),
            },
        ),
        schema=_write_schema(config.n_headlines),
        schema_name="newsletter_headlines",
    )
    for item in written["headlines"]:
        item["cluster_id"] = as_cluster_id(item["cluster_id"])
    for item in written["headlines"]:
        print()
        print(item.get("headline"))
        print(item.get("details"))
    return {**written, "reason": selection["reason"], "selected": selection["headlines"]}


def write_stories(llm, config, reader_topics, past_days, writing_style, context, selection, model=None):
    from editorial.stories import _write_schema

    step = _prompt_step("stories_to_watch", "write")
    values = _values(config, reader_topics, past_days, context, writing_style)
    values["past_sections"] = context["past_stories"]
    written = _complete(
        llm,
        config,
        "stories write",
        model,
        instructions=render(step["system"], values),
        user=render(
            step["user"],
            {
                **values,
                "reporting_material": _reporting_blocks(
                    selection["stories_to_watch"],
                    context["articles"],
                    "STORY",
                    ("headline", "watch_for", "confidence"),
                ),
            },
        ),
        schema=_write_schema(config.n_stories_to_watch),
        schema_name="stories_to_watch",
    )
    for item in written["stories_to_watch"]:
        item["cluster_id"] = as_cluster_id(item["cluster_id"])
    for item in written["stories_to_watch"]:
        print()
        print(item.get("headline"))
        print(item.get("watch_for"))
        print(item.get("details"))
    return {**written, "reason": selection["reason"], "selected": selection["stories_to_watch"]}


def _review_values(config, reader_topics, writing_style, draft):
    values = config.prompt_values(reader_topics)
    values["writing_style"] = writing_style or ""
    values["draft_section"] = draft
    return values


def review_main_section(
    llm, config, reader_topics, past_days, writing_style, context, selection, written, model=None
):
    if not (written.get("title") or written.get("body")):
        raise RuntimeError("Main section has not been written")
    step = _prompt_step("main_section_review", "review_revise")
    draft = f"Title: {written.get('title') or ''}\n\n{written.get('body') or ''}"
    values = _review_values(config, reader_topics, writing_style, draft)
    revised = _complete(
        llm,
        config,
        "main-section review",
        model,
        instructions=render(step["system"], values),
        user=render(step["user"], values),
        schema=WRITE_SCHEMA,
        schema_name="main_section_review",
    )
    print(revised.get("title"))
    print()
    print(revised.get("body"))
    return revised


def review_headlines(
    llm, config, reader_topics, past_days, writing_style, context, selection, written, model=None
):
    from editorial.headlines import _write_schema

    headlines = written.get("headlines") or []
    if not headlines:
        raise RuntimeError("Headlines have not been written")
    step = _prompt_step("headlines_review", "review_revise")
    values = _review_values(
        config,
        reader_topics,
        writing_style,
        json.dumps(headlines, ensure_ascii=False, indent=2),
    )
    revised = _complete(
        llm,
        config,
        "headlines review",
        model,
        instructions=render(step["system"], values),
        user=render(step["user"], values),
        schema=_write_schema(config.n_headlines),
        schema_name="headlines_review",
    )
    for item in revised["headlines"]:
        item["cluster_id"] = as_cluster_id(item["cluster_id"])
    for item in revised["headlines"]:
        print()
        print(item.get("headline"))
        print(item.get("details"))
    return revised


def review_stories(
    llm, config, reader_topics, past_days, writing_style, context, selection, written, model=None
):
    from editorial.stories import _write_schema

    stories = written.get("stories_to_watch") or []
    if not stories:
        raise RuntimeError("Stories to watch have not been written")
    step = _prompt_step("stories_to_watch_review", "review_revise")
    values = _review_values(
        config,
        reader_topics,
        writing_style,
        json.dumps(stories, ensure_ascii=False, indent=2),
    )
    revised = _complete(
        llm,
        config,
        "stories review",
        model,
        instructions=render(step["system"], values),
        user=render(step["user"], values),
        schema=_write_schema(config.n_stories_to_watch),
        schema_name="stories_to_watch_review",
    )
    for item in revised["stories_to_watch"]:
        item["cluster_id"] = as_cluster_id(item["cluster_id"])
    for item in revised["stories_to_watch"]:
        print()
        print(item.get("headline"))
        print(item.get("watch_for"))
        print(item.get("details"))
    return revised


def assemble_newsletter(
    reader,
    planned,
    written_main,
    reviewed_main,
    written_headlines,
    reviewed_headlines,
    written_stories,
    reviewed_stories,
) -> dict:
    """Reviewed text is what gets saved and mailed. Candidates stay available beside it."""
    return {
        "email": reader["email"],
        "topics": list(reader["topics"]),
        "writing_style": reader.get("writing_style") or "",
        "main_section": {
            "title": reviewed_main["title"],
            "body": reviewed_main["body"],
            "selected_plan": written_main["selected_plan"],
            "reason": written_main["reason"],
        },
        "headlines": {
            "headlines": reviewed_headlines["headlines"],
            "reason": written_headlines["reason"],
        },
        "stories_to_watch": {
            "stories_to_watch": reviewed_stories["stories_to_watch"],
            "reason": written_stories["reason"],
        },
        "main_section_candidate_plans": planned["main_sections"],
        "candidate_headlines": planned["headlines"],
        "candidate_stories_to_watch": planned["stories_to_watch"],
    }


def produce_newsletter(llm, reader, clusters, articles, config, s3=None, model=None, review_model=None) -> dict:
    s3 = s3 or make_s3_client(config)
    job_date = config.resolve_job_date()
    topics = list(reader["topics"])
    writing_style = str(reader.get("writing_style") or "")
    past_count = int(config.past_days)
    names = lookback_dates(job_date, past_count)
    today = score_day(
        {"job_date": job_date, "articles": articles, "clusters": clusters},
        topics,
        config,
    )
    days = {job_date: today}
    for name in names:
        days[name] = score_day(load_day(config, name, s3), topics, config)
    context = build_newsletter_context(days, job_date, names, reader["email"], s3, config)
    planned = plan_newsletter(llm, config, topics, past_count, context, model=model)
    selection = select_newsletter(llm, config, topics, past_count, context, planned, model=model)
    written_main = write_main_section(
        llm, config, topics, past_count, writing_style, context, selection, model=model
    )
    written_headlines = write_headlines(
        llm, config, topics, past_count, writing_style, context, selection, model=model
    )
    written_stories = write_stories(
        llm, config, topics, past_count, writing_style, context, selection, model=model
    )
    review = review_model or model
    reviewed_main = review_main_section(
        llm, config, topics, past_count, writing_style, context, selection, written_main, model=review
    )
    reviewed_headlines = review_headlines(
        llm,
        config,
        topics,
        past_count,
        writing_style,
        context,
        selection,
        written_headlines,
        model=review,
    )
    reviewed_stories = review_stories(
        llm,
        config,
        topics,
        past_count,
        writing_style,
        context,
        selection,
        written_stories,
        model=review,
    )
    return assemble_newsletter(
        reader,
        planned,
        written_main,
        reviewed_main,
        written_headlines,
        reviewed_headlines,
        written_stories,
        reviewed_stories,
    )
