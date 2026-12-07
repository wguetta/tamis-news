from __future__ import annotations

from editorial.config import EditorialConfig
from editorial.edition import produce_newsletter
from editorial.llm import LlmClient
from editorial.s3 import save_newsletters


def write_for_reader(
    llm: LlmClient,
    reader: dict,
    clusters: list[dict],
    articles: list[dict],
    config: EditorialConfig,
    s3=None,
) -> dict:
    print(f"Writing newsletter for {reader['email']}")
    return produce_newsletter(llm, reader, clusters, articles, config, s3=s3)


def write_for_readers(
    llm: LlmClient,
    readers: list[dict],
    clusters: list[dict],
    articles: list[dict],
    config: EditorialConfig,
    persist: bool = True,
    s3=None,
) -> list[dict]:
    newsletters = [
        write_for_reader(llm, reader, clusters, articles, config, s3=s3)
        for reader in readers
    ]
    if persist:
        save_newsletters(newsletters, config, s3=s3)
    return newsletters
