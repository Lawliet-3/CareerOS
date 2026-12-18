import argparse
import asyncio
import json
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from careeros.config import get_settings
from careeros.db.session import get_session_factory
from careeros.evaluation.sampling import sample_eval_jobs
from careeros.evaluation.skill_extraction import (
    compare_reports,
    evaluate_skill_extractor,
    load_golden_examples,
)
from careeros.ingestion.ashby import AshbyCollector
from careeros.ingestion.base import JobCollector
from careeros.ingestion.greenhouse import GreenhouseCollector
from careeros.ingestion.lever import LeverCollector
from careeros.ingestion.scheduler import run_sync_loop
from careeros.ingestion.service import IngestionService
from careeros.ingestion.smartrecruiters import SmartRecruitersCollector
from careeros.ingestion.sync import (
    SourceSyncService,
    load_source_specs,
    load_starter_source_specs,
)
from careeros.ingestion.workable import WorkableCollector
from careeros.services.job_normalization import JobNormalizationService
from careeros.services.job_skill_service import JobSkillService
from careeros.services.llm_skill_extraction import (
    HybridSkillExtractor,
    OpenAICompatibleSkillExtractor,
)
from careeros.services.ontology_seed import seed_skill_ontology
from careeros.services.skill_extraction import RuleBasedSkillExtractor, SkillExtractor


async def _preview_collector(
    collector: JobCollector, limit: int, include_raw: bool
) -> None:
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


async def _ingest_collector(collector: JobCollector) -> None:
    result = await IngestionService(get_session_factory()).ingest(collector)
    print(json.dumps(result.as_dict()))


async def _seed_skills() -> None:
    result = await seed_skill_ontology(get_session_factory())
    print(json.dumps(asdict(result)))


async def _extract_skills(limit: int, extractor_mode: str, max_llm_calls: int) -> None:
    rule_extractor = RuleBasedSkillExtractor()
    extractor: SkillExtractor = rule_extractor
    if extractor_mode == "hybrid":
        settings = get_settings()
        if not settings.llm_api_base_url or not settings.llm_api_key:
            raise SystemExit(
                "CAREEROS_LLM_API_BASE_URL and CAREEROS_LLM_API_KEY must be set for "
                "--extractor hybrid"
            )
        llm_extractor = OpenAICompatibleSkillExtractor(
            base_url=settings.llm_api_base_url,
            api_key=settings.llm_api_key,
            model=settings.llm_model,
            ontology=rule_extractor.ontology,
            timeout_seconds=settings.llm_timeout_seconds,
        )
        extractor = HybridSkillExtractor(
            rule_extractor=rule_extractor,
            llm_extractor=llm_extractor,
            max_llm_escalations=max_llm_calls,
            fallback_on_error=True,
        )
    result = await JobSkillService(get_session_factory(), extractor=extractor).extract_stale_jobs(
        limit=limit
    )
    print(json.dumps(result.as_dict()))


async def _run_scheduler(
    interval_minutes: float,
    delay_seconds: float,
    extract_limit: int,
    max_cycles: int | None,
    starter_if_empty: bool,
) -> None:
    summaries = await run_sync_loop(
        get_session_factory(),
        interval_seconds=interval_minutes * 60.0,
        starter_if_empty=starter_if_empty,
        delay_seconds=delay_seconds,
        extract_limit=extract_limit,
        max_cycles=max_cycles,
    )
    print(json.dumps([item.as_dict() for item in summaries], indent=2))


async def _normalize_jobs(only_unknown: bool, limit: int) -> None:
    result = await JobNormalizationService(get_session_factory()).normalize_jobs(
        only_unknown=only_unknown, limit=limit
    )
    print(json.dumps(result.as_dict()))


async def _sync_sources(
    config: Path | None,
    starter: bool,
    delay_seconds: float,
    extract_skills: bool,
    extract_limit: int,
) -> None:
    if starter:
        specs = load_starter_source_specs()
    elif config is not None:
        specs = load_source_specs(config)
    else:
        specs = None
    service = SourceSyncService(
        get_session_factory(),
        timeout_seconds=get_settings().http_timeout_seconds,
    )
    summary = await service.sync_sources(
        specs,
        delay_seconds=delay_seconds,
        extract_skills=extract_skills,
        extract_limit=extract_limit,
    )
    print(json.dumps(summary.as_dict(), indent=2))


async def _sample_eval_jobs(limit: int, output: Path | None, include_predictions: bool) -> None:
    examples = await sample_eval_jobs(
        get_session_factory(),
        limit=limit,
        include_predictions=include_predictions,
    )
    rendered = json.dumps(examples, indent=2, ensure_ascii=False)
    if output is not None:
        await asyncio.to_thread(output.write_text, rendered + "\n", encoding="utf-8")
    else:
        print(rendered)


def _build_eval_extractor(mode: str) -> SkillExtractor:
    rule_extractor = RuleBasedSkillExtractor()
    if mode == "rules":
        return rule_extractor
    settings = get_settings()
    if not settings.llm_api_base_url or not settings.llm_api_key:
        raise SystemExit(
            "CAREEROS_LLM_API_BASE_URL and CAREEROS_LLM_API_KEY must be set for "
            f"--extractor {mode}"
        )
    llm_extractor = OpenAICompatibleSkillExtractor(
        base_url=settings.llm_api_base_url,
        api_key=settings.llm_api_key,
        model=settings.llm_model,
        ontology=rule_extractor.ontology,
        timeout_seconds=settings.llm_timeout_seconds,
    )
    if mode == "llm":
        return llm_extractor
    return HybridSkillExtractor(rule_extractor=rule_extractor, llm_extractor=llm_extractor)


def _evaluate_skills(
    dataset: Path | None,
    extractor_mode: str,
    compare_baseline: bool,
) -> None:
    examples = load_golden_examples(dataset)
    extractor = _build_eval_extractor(extractor_mode)
    report = evaluate_skill_extractor(extractor, examples)
    if compare_baseline and extractor_mode != "rules":
        baseline = evaluate_skill_extractor(RuleBasedSkillExtractor(), examples)
        comparison = compare_reports(baseline, report)
        payload: dict[str, object] = {
            "baseline": baseline.as_dict(),
            "candidate": report.as_dict(),
            "comparison": comparison.as_dict(),
        }
        print(json.dumps(payload, indent=2))
        return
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

    ingest_greenhouse = subparsers.add_parser(
        "ingest-greenhouse", help="Collect and persist a complete Greenhouse board snapshot"
    )
    ingest_greenhouse.add_argument("--board-token", required=True)
    ingest_greenhouse.add_argument("--company-name")

    lever = subparsers.add_parser(
        "collect-lever", help="Preview normalized jobs from a public Lever board"
    )
    lever.add_argument("--site-slug", required=True)
    lever.add_argument("--company-name")
    lever.add_argument("--region", choices=["us", "eu"], default="us")
    lever.add_argument("--limit", type=int, default=10)
    lever.add_argument(
        "--include-raw", action="store_true", help="Include the original source payload"
    )

    ingest_lever = subparsers.add_parser(
        "ingest-lever", help="Collect and persist a complete Lever board snapshot"
    )
    ingest_lever.add_argument("--site-slug", required=True)
    ingest_lever.add_argument("--company-name")
    ingest_lever.add_argument("--region", choices=["us", "eu"], default="us")

    ashby = subparsers.add_parser(
        "collect-ashby", help="Preview normalized jobs from a public Ashby job board"
    )
    ashby.add_argument("--board-name", required=True)
    ashby.add_argument("--company-name")
    ashby.add_argument("--limit", type=int, default=10)
    ashby.add_argument(
        "--include-raw", action="store_true", help="Include the original source payload"
    )

    ingest_ashby = subparsers.add_parser(
        "ingest-ashby", help="Collect and persist a complete Ashby board snapshot"
    )
    ingest_ashby.add_argument("--board-name", required=True)
    ingest_ashby.add_argument("--company-name")

    smartrecruiters = subparsers.add_parser(
        "collect-smartrecruiters",
        help="Preview normalized jobs from a public SmartRecruiters board",
    )
    smartrecruiters.add_argument("--company-id", required=True)
    smartrecruiters.add_argument("--company-name")
    smartrecruiters.add_argument("--limit", type=int, default=10)
    smartrecruiters.add_argument(
        "--include-raw", action="store_true", help="Include the original source payload"
    )

    ingest_sr = subparsers.add_parser(
        "ingest-smartrecruiters",
        help="Collect and persist a complete SmartRecruiters board snapshot",
    )
    ingest_sr.add_argument("--company-id", required=True)
    ingest_sr.add_argument("--company-name")

    workable = subparsers.add_parser(
        "collect-workable", help="Preview normalized jobs from a public Workable board"
    )
    workable.add_argument("--account-slug", required=True)
    workable.add_argument("--company-name")
    workable.add_argument("--limit", type=int, default=10)
    workable.add_argument(
        "--include-raw", action="store_true", help="Include the original source payload"
    )

    ingest_workable = subparsers.add_parser(
        "ingest-workable", help="Collect and persist a complete Workable board snapshot"
    )
    ingest_workable.add_argument("--account-slug", required=True)
    ingest_workable.add_argument("--company-name")

    sync_sources = subparsers.add_parser(
        "sync-sources",
        help="Ingest all enabled job sources, a JSON manifest, or the starter board set",
    )
    sync_sources.add_argument("--config", type=Path)
    sync_sources.add_argument(
        "--starter", action="store_true", help="Ingest the packaged starter public boards"
    )
    sync_sources.add_argument("--delay-seconds", type=float, default=0.5)
    sync_sources.add_argument(
        "--no-extract", action="store_true", help="Skip stale skill extraction after sync"
    )
    sync_sources.add_argument("--extract-limit", type=int, default=500)

    scheduler = subparsers.add_parser(
        "run-scheduler",
        help="Run a periodic sync worker loop over enabled or starter job sources",
    )
    scheduler.add_argument("--interval-minutes", type=float, default=360.0)
    scheduler.add_argument("--delay-seconds", type=float, default=0.5)
    scheduler.add_argument("--extract-limit", type=int, default=500)
    scheduler.add_argument("--max-cycles", type=int)
    scheduler.add_argument(
        "--no-starter-if-empty",
        action="store_true",
        help="Do not fall back to the starter manifest when no enabled DB sources exist",
    )

    subparsers.add_parser("seed-skills", help="Load the packaged skill ontology into the database")

    extract = subparsers.add_parser(
        "extract-skills", help="Extract ontology skills from stale active jobs"
    )
    extract.add_argument("--limit", type=int, default=100)
    extract.add_argument("--extractor", choices=["rules", "hybrid"], default="rules")
    extract.add_argument(
        "--max-llm-calls",
        type=int,
        default=50,
        help="Maximum LLM escalations per run when using --extractor hybrid",
    )

    normalize = subparsers.add_parser(
        "normalize-jobs",
        help="Backfill normalized work_mode, seniority, role_family, and salary on stored jobs",
    )
    normalize.add_argument(
        "--all", action="store_true", help="Re-classify all jobs instead of only unknown ones"
    )
    normalize.add_argument("--limit", type=int, default=1000)

    sample_eval = subparsers.add_parser(
        "sample-eval-jobs",
        help="Export balanced active job postings as GoldenExample JSON for annotation",
    )
    sample_eval.add_argument("--limit", type=int, default=50)
    sample_eval.add_argument("--output", type=Path)
    sample_eval.add_argument(
        "--no-predictions",
        action="store_true",
        help="Emit empty expected lists instead of rules-v4 pre-annotations",
    )

    evaluate = subparsers.add_parser(
        "evaluate-skills", help="Evaluate skill extraction on a golden dataset"
    )
    evaluate.add_argument("--dataset", type=Path)
    evaluate.add_argument("--extractor", choices=["rules", "llm", "hybrid"], default="rules")
    evaluate.add_argument(
        "--compare-baseline",
        action="store_true",
        help="Compare non-rules extractor against the RuleBasedSkillExtractor baseline",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    timeout = get_settings().http_timeout_seconds
    collector: JobCollector

    if args.command == "collect-greenhouse":
        if args.limit < 1:
            raise SystemExit("--limit must be at least 1")
        collector = GreenhouseCollector(
            args.board_token, company_name=args.company_name, timeout_seconds=timeout
        )
        asyncio.run(_preview_collector(collector, args.limit, args.include_raw))
    elif args.command == "ingest-greenhouse":
        collector = GreenhouseCollector(
            args.board_token, company_name=args.company_name, timeout_seconds=timeout
        )
        asyncio.run(_ingest_collector(collector))
    elif args.command == "collect-lever":
        if args.limit < 1:
            raise SystemExit("--limit must be at least 1")
        region: Literal["us", "eu"] = "eu" if args.region == "eu" else "us"
        collector = LeverCollector(
            args.site_slug,
            company_name=args.company_name,
            region=region,
            timeout_seconds=timeout,
        )
        asyncio.run(_preview_collector(collector, args.limit, args.include_raw))
    elif args.command == "ingest-lever":
        region = "eu" if args.region == "eu" else "us"
        collector = LeverCollector(
            args.site_slug,
            company_name=args.company_name,
            region=region,
            timeout_seconds=timeout,
        )
        asyncio.run(_ingest_collector(collector))
    elif args.command == "collect-ashby":
        if args.limit < 1:
            raise SystemExit("--limit must be at least 1")
        collector = AshbyCollector(
            args.board_name, company_name=args.company_name, timeout_seconds=timeout
        )
        asyncio.run(_preview_collector(collector, args.limit, args.include_raw))
    elif args.command == "ingest-ashby":
        collector = AshbyCollector(
            args.board_name, company_name=args.company_name, timeout_seconds=timeout
        )
        asyncio.run(_ingest_collector(collector))
    elif args.command == "collect-smartrecruiters":
        if args.limit < 1:
            raise SystemExit("--limit must be at least 1")
        collector = SmartRecruitersCollector(
            args.company_id, company_name=args.company_name, timeout_seconds=timeout
        )
        asyncio.run(_preview_collector(collector, args.limit, args.include_raw))
    elif args.command == "ingest-smartrecruiters":
        collector = SmartRecruitersCollector(
            args.company_id, company_name=args.company_name, timeout_seconds=timeout
        )
        asyncio.run(_ingest_collector(collector))
    elif args.command == "collect-workable":
        if args.limit < 1:
            raise SystemExit("--limit must be at least 1")
        collector = WorkableCollector(
            args.account_slug, company_name=args.company_name, timeout_seconds=timeout
        )
        asyncio.run(_preview_collector(collector, args.limit, args.include_raw))
    elif args.command == "ingest-workable":
        collector = WorkableCollector(
            args.account_slug, company_name=args.company_name, timeout_seconds=timeout
        )
        asyncio.run(_ingest_collector(collector))
    elif args.command == "sync-sources":
        if args.starter and args.config is not None:
            raise SystemExit("--config and --starter cannot be used together")
        if args.delay_seconds < 0:
            raise SystemExit("--delay-seconds must be non-negative")
        if args.extract_limit < 1:
            raise SystemExit("--extract-limit must be at least 1")
        asyncio.run(
            _sync_sources(
                args.config,
                args.starter,
                args.delay_seconds,
                not args.no_extract,
                args.extract_limit,
            )
        )
    elif args.command == "run-scheduler":
        if args.interval_minutes < 0:
            raise SystemExit("--interval-minutes must be non-negative")
        if args.delay_seconds < 0:
            raise SystemExit("--delay-seconds must be non-negative")
        if args.extract_limit < 1:
            raise SystemExit("--extract-limit must be at least 1")
        if args.max_cycles is not None and args.max_cycles < 1:
            raise SystemExit("--max-cycles must be at least 1")
        asyncio.run(
            _run_scheduler(
                args.interval_minutes,
                args.delay_seconds,
                args.extract_limit,
                args.max_cycles,
                not args.no_starter_if_empty,
            )
        )
    elif args.command == "seed-skills":
        asyncio.run(_seed_skills())
    elif args.command == "extract-skills":
        if args.limit < 1:
            raise SystemExit("--limit must be at least 1")
        if args.max_llm_calls < 0:
            raise SystemExit("--max-llm-calls must be non-negative")
        asyncio.run(_extract_skills(args.limit, args.extractor, args.max_llm_calls))
    elif args.command == "normalize-jobs":
        if args.limit < 1:
            raise SystemExit("--limit must be at least 1")
        asyncio.run(_normalize_jobs(not args.all, args.limit))
    elif args.command == "sample-eval-jobs":
        if args.limit < 1:
            raise SystemExit("--limit must be at least 1")
        asyncio.run(
            _sample_eval_jobs(args.limit, args.output, not args.no_predictions)
        )
    elif args.command == "evaluate-skills":
        _evaluate_skills(args.dataset, args.extractor, args.compare_baseline)


if __name__ == "__main__":
    main()
