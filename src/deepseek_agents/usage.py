from .security import require


def amount(prices, hit, miss, out):
    cached, raw, generated = prices
    return round((cached * hit + raw * miss + generated * out) / 1_000_000, 9)


def usage(prices, data):
    prompt = data["prompt_tokens"]
    output = data["completion_tokens"]
    hits = data.get(
        "prompt_cache_hit_tokens", data.get("prompt_tokens_details", {}).get("cached_tokens", 0)
    )
    require(
        all(type(i) is int and i >= 0 for i in (prompt, output, hits)) and hits <= prompt,
        "invalid usage",
    )
    return prompt, output, hits, amount(prices, hits, prompt - hits, output)
