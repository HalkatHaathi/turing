"""Does the Provider in an env file really read from its cache? Sends two small real requests, which cost money.

    .venv/bin/python -m smoke.prompt_cache anthropic.env
"""
import sys
import uuid

from cloud_agent.provider import AnthropicProvider, OpenAIProvider, read_env

settings = read_env(sys.argv[1] if len(sys.argv) > 1 else "anthropic.env")
make = AnthropicProvider if settings.get("CLOUD_AGENT_PROVIDER") == "anthropic" else OpenAIProvider
provider = make(settings["CLOUD_AGENT_API_KEY"], settings["CLOUD_AGENT_MODEL"], settings["CLOUD_AGENT_BASE_URL"])
# long enough for every model's smallest cacheable size, and new each run so an earlier one cannot count
system = f"Run {uuid.uuid4()}.\n" + "You carry out one task in a repository and describe what you changed.\n" * 500
history = [{"role": "system", "text": system}, {"role": "user", "text": "Reply with the word ready."}]
for request in (1, 2):
    reply = provider.complete(history, [])
    usage = reply.get("usage")
    if not usage:
        raise SystemExit("the Provider reports no token use, so caching cannot be checked")
    print(f"request {request}: {usage['input']} tokens in, {usage.get('cached', 0)} read from the cache")
    history += [{"role": "assistant", "text": reply["text"]}, {"role": "user", "text": "Again."}]
if not usage.get("cached"):
    raise SystemExit("nothing was read from the cache")
