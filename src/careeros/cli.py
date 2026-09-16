import argparse
import asyncio
import json
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

from careeros.config import get_settings
from careeros.db.session import get_session_factory
from careeros.evaluation.skill_extraction import (
    evaluate_skill_extractor,
    load_golden_examples,
)
from careeros.ingestion.greenhouse import GreenhouseCollector
from careeros.ingestion.service import IngestionService
from careeros.services.job_skill_service import JobSkillService
from careeros.services.ontology_seed import seed_skill_ontology
from careeros.services.skill_extraction import RuleBasedSkillExtractor


async def _collect_greenhouse(
    board_token: str, company_name: str | None, limit: int, include_raw: bool
) -> None:
    collector = GreenhouseCollector(
        board_token,
        company_name=company_name,
        timeout_seconds=get_settings().http_timeout_seconds,
    )
    count = 0
    async for job in collector.collect():
        print(
            json.dumps(
                job.model_dump(mode="json", exclude=set() if include_raw else {"raw_payload"}),
                ensure_ascii=False,
            )
        )
        count += 1
        if count >= limit:
            break


async def _ingest_greenhouse(board_token: str, company_name: str | None) -> None:
    collector = GreenhouseCollector(
        board_token,
        company_name=company_name,
        timeout_seconds=get_settings().http_timeout_seconds,
    )
    result = await IngestionService(get_session_factory()).ingest(collector)
    print(json.dumps(result.as_dict()))


async def _seed_skills() -> None:
    result = await seed_skill_ontology(get_session_factory())
    print(json.dumps(asdict(result)))


async def _extract_skills(limit: int) -> None:
    result = await JobSkillService(get_session_factory()).extract_stale_jobs(limit=limit)
    print(json.dumps(result.as_dict()))


def _evaluate_skills(dataset: Path | None) -> None:
    extractor = RuleBasedSkillExtractor()
    report = evaluate_skill_extractor(extractor, load_golden_examples(dataset))
    print(json.dumps(report.as_dict(), indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="careeros")
    subparsers = parser.add_subparsers(dest="command", required=True)
    greenhouse = subparsers.add_parser(
        "collect-greenhouse", help="Preview normalized jobs from a public Greenhouse board"
    )
    greenhouse.add_argument("--board-token", required=True)
    greenhouse.add_argument("--company-name")
    greenhouse.add_argument("--limit", type=int, default=10)
    greenhouse.add_argument(
        "--include-raw", action="store_true", help="Include the original source payload"
    )
    ingest = subparsers.add_parser(
        "ingest-greenhouse", help="Collect and persist a complete Greenhouse board snapshot"
    )
    ingest.add_argument("--board-token", required=True)
    ingest.add_argument("--company-name")
    subparsers.add_parser("seed-skills", help="Load the packaged skill ontology into the database")
    extract = subparsers.add_parser(
        "extract-skills", help="Extract ontology skills from stale active jobs"
    )
    extract.add_argument("--limit", type=int, default=100)
    evaluate = subparsers.add_parser(
        "evaluate-skills", help="Evaluate the rule-based extractor on a golden dataset"
    )
    evaluate.add_argument("--dataset", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.command == "collect-greenhouse":
        if args.limit < 1:
            raise SystemExit("--limit must be at least 1")
        asyncio.run(
            _collect_greenhouse(args.board_token, args.company_name, args.limit, args.include_raw)
        )
    elif args.command == "ingest-greenhouse":
        asyncio.run(_ingest_greenhouse(args.board_token, args.company_name))
    elif args.command == "seed-skills":
        asyncio.run(_seed_skills())
    elif args.command == "extract-skills":
        if args.limit < 1:
            raise SystemExit("--limit must be at least 1")
        asyncio.run(_extract_skills(args.limit))
    elif args.command == "evaluate-skills":
        _evaluate_skills(args.dataset)


if __name__ == "__main__":
    main()
