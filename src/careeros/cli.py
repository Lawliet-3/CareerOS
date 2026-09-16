import argparse
import asyncio
import json
from collections.abc import Sequence

from careeros.config import get_settings
from careeros.ingestion.greenhouse import GreenhouseCollector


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
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.limit < 1:
        raise SystemExit("--limit must be at least 1")
    if args.command == "collect-greenhouse":
        asyncio.run(
            _collect_greenhouse(args.board_token, args.company_name, args.limit, args.include_raw)
        )


if __name__ == "__main__":
    main()
