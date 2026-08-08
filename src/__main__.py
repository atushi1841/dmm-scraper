"""
DMM.com Scraper — Apify Actor entry point.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from scraper import scrape_category, scrape_product_ids


def main() -> None:
    try:
        from apify import Actor
        import asyncio
    except ImportError:
        import argparse
        import json

        parser = argparse.ArgumentParser(description="DMM.com Scraper")
        parser.add_argument("--mode", default="category", choices=["category", "product_ids"])
        parser.add_argument("--category", default="dvd")
        parser.add_argument("--ids", default="")
        parser.add_argument("--max", type=int, default=10)
        parser.add_argument("--output", default="dmm_results.json")
        args = parser.parse_args()

        if args.mode == "category":
            items = scrape_category(args.category, args.max)
        else:
            ids = [i.strip() for i in args.ids.split(",") if i.strip()]
            items = scrape_product_ids(ids)

        output = [i.to_dict() for i in items]
        Path(args.output).write_text(json.dumps(output, ensure_ascii=False, indent=2))
        print(f"Saved {len(output)} items to {args.output}")
        return

    async def run_actor():
        async with Actor:
            inp = await Actor.get_input() or {}
            mode = inp.get("searchMode", "category")
            category = inp.get("category", "dvd")
            product_ids_str = inp.get("productIds", "")
            max_results = max(1, int(inp.get("maxResults", 50)))

            proxy_input = inp.get("proxyConfiguration")
            proxy_url = None
            if proxy_input:
                proxy_config = await Actor.create_proxy_configuration(actor_proxy_input=proxy_input)
                if proxy_config:
                    proxy_url = await proxy_config.new_url()

            Actor.log.info(f"Mode={mode} category={category} max={max_results} proxy={proxy_url}")

            if mode == "product_ids":
                ids = [i.strip() for i in product_ids_str.split(",") if i.strip()]
                items = scrape_product_ids(ids, proxy=proxy_url)
            else:
                items = scrape_category(category, max_results, proxy=proxy_url)

            Actor.log.info(f"Scraped {len(items)} items")
            for item in items:
                await Actor.push_data(item.to_dict())

    asyncio.run(run_actor())


if __name__ == "__main__":
    main()
