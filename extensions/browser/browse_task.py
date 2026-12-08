#!/usr/bin/env python3
"""
Tier 2 autonomous browser worker for Mneme.

Delegates a multi-step web task to a `browser-use` sub-agent backed by a
running Mneme proxy (OpenAI-compatible `/v1` endpoint), keeping intermediate
DOM snapshots out of the main agent's context window.

Requires optional Tier 2 dependencies:
    ./install.sh --with-browser-use
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Run an autonomous browser-use task via a Mneme proxy."
    )
    p.add_argument("task", help="Natural-language web task to perform.")
    p.add_argument(
        "--proxy-url",
        default=os.environ.get("MNEME_PROXY_URL", "http://localhost:8080"),
        help="Base URL of the Mneme proxy (default: http://localhost:8080).",
    )
    p.add_argument(
        "--model",
        default=os.environ.get("MNEME_BROWSER_MODEL", "default"),
        help="Model name forwarded to the proxy (default: 'default').",
    )
    p.add_argument(
        "--token",
        default=os.environ.get("MNEME_API_TOKEN", "mneme-local"),
        help="Bearer API token for guarded proxies (or set MNEME_API_TOKEN).",
    )
    p.add_argument(
        "--max-steps",
        type=int,
        default=15,
        help="Maximum browser-use agent steps (default: 15).",
    )
    p.add_argument(
        "--headed",
        action="store_true",
        help="Show the browser window instead of running headless.",
    )
    return p.parse_args()


async def run_task(args: argparse.Namespace) -> str:
    try:
        from browser_use import Agent, Browser, BrowserConfig  # type: ignore
        from langchain_openai import ChatOpenAI  # type: ignore
    except ImportError as exc:
        print(
            "Tier 2 dependencies not installed. Run:\n"
            "  ./extensions/browser/install.sh --with-browser-use\n"
            f"(missing: {exc.name})",
            file=sys.stderr,
        )
        sys.exit(2)

    base_url = args.proxy_url.rstrip("/") + "/v1"
    llm = ChatOpenAI(
        base_url=base_url,
        api_key=args.token or "mneme-local",
        model=args.model,
        temperature=0.0,
    )
    browser = Browser(config=BrowserConfig(headless=not args.headed))
    try:
        agent = Agent(task=args.task, llm=llm, browser=browser)
        history = await agent.run(max_steps=args.max_steps)
        result = history.final_result()
        return result if result is not None else str(history)
    finally:
        await browser.close()


def main() -> None:
    args = parse_args()
    output = asyncio.run(run_task(args))
    print(output)


if __name__ == "__main__":
    main()
