"""Continue a feed from a saved cursor by re-sending the page's OWN pagination request.

When Facebook's page loads the next batch of posts it POSTs to /api/graphql/ with a form body that
contains `variables={"cursor": "...", ...}`. We keep a copy of that request (see NetworkCapture.templates)
and later send it again from inside the same logged-in tab with only the cursor changed:

  * same origin, same cookies, same tokens, same query (doc_id) -> identical to a normal "load more"
  * no scrolling and no DOM growth -> works for tens of thousands of items without running out of memory
  * resume after a crash jumps straight to the saved cursor instead of re-scrolling everything
Requests are still spaced out with human-like random delays by the caller.
"""
from __future__ import annotations

import json
from urllib.parse import parse_qsl, urlencode

KEEP_HEADERS = ("content-type", "x-fb-friendly-name", "x-fb-lsd", "x-asbd-id", "x-fb-qpl-active-flows")

FETCH_JS = """async ([url, headers, body]) => {
    const r = await fetch(url, {method: 'POST', headers, body, credentials: 'include'});
    return [r.status, await r.text()];
}"""


def with_cursor(post_data: str, cursor: str) -> str:
    pairs = parse_qsl(post_data, keep_blank_values=True)
    out = []
    for k, v in pairs:
        if k == "variables":
            variables = json.loads(v)
            keys = [k2 for k2 in variables if k2 == "cursor"] or \
                   [k2 for k2 in variables if "cursor" in k2.lower() or k2 in ("after",)]
            for k2 in keys or ["cursor"]:
                variables[k2] = cursor
            v = json.dumps(variables, separators=(",", ":"))
        out.append((k, v))
    return urlencode(out)


async def replay(page, template: dict, cursor: str) -> tuple[int, str]:
    headers = {k: v for k, v in template["headers"].items() if k.lower() in KEEP_HEADERS}
    headers.setdefault("content-type", "application/x-www-form-urlencoded")
    status, text = await page.evaluate(FETCH_JS, [template["url"], headers, with_cursor(template["post_data"], cursor)])
    return status, text
