"""Load the model connection settings for the TinyAgent demo."""
import hashlib
import json
import sys
from itertools import count
from pathlib import Path


def load_env():
    path = Path(__file__).resolve().parents[2] / ".env"
    if not path.exists():
        sys.exit("Missing .env at the repo root. Create it with OPENAI_BASE_URL, OPENAI_API_KEY and MODEL.")
    env = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip('"').strip("'")
    for key in ("OPENAI_BASE_URL", "OPENAI_API_KEY", "MODEL"):
        if not env.get(key):
            sys.exit(f"{key} is not set in .env")
    return env


def live_response(env):
    from openai import OpenAI

    client = OpenAI(base_url=env["OPENAI_BASE_URL"], api_key=env["OPENAI_API_KEY"],
                    timeout=120.0, max_retries=0)
    ids = count()

    def generate(messages, tools):
        try:
            reply = client.chat.completions.create(
                model=env["MODEL"], messages=messages, tools=tools, temperature=0, parallel_tool_calls=False,
            )
        except Exception as error:
            raise RuntimeError(f"Model request failed with {type(error).__name__}") from None
        if not reply.choices:
            raise RuntimeError("The model returned no response choices")
        message = reply.choices[0].message
        usage = reply.usage
        calls = [c.model_dump() for c in message.tool_calls or []]
        for call in calls:  # the server picks a random id and the id goes back into the next prompt
            call["id"] = f"call_{next(ids)}"
        return {"content": message.content, "tool_calls": calls,
                "input_tokens": usage.prompt_tokens if usage else None,
                "output_tokens": usage.completion_tokens if usage else None}

    return generate


def cached_response(generate, cache, mode, model):
    """Wrap a model call with an on disk reply cache, kept apart from the Prism and baseline caches.
    mode is force (always call the model and save the reply) or only (replay saved replies and fail on a miss)."""
    def respond(messages, tools):
        key = hashlib.sha256(json.dumps([model, messages, tools], sort_keys=True).encode()).hexdigest()
        path = cache / f"{key}.json"
        if mode == "only":
            if not path.exists():
                raise RuntimeError(f"no cached reply for prompt {key[:12]}")
            return {**json.loads(path.read_text(encoding="utf-8")), "cache_hit": True}
        reply = generate(messages, tools)
        cache.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(reply), encoding="utf-8")
        return reply

    return respond
