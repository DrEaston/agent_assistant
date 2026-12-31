"""Prediction only. The only network operation is loopback chat completion."""
from collections import Counter
from dataclasses import dataclass, replace
from http.client import HTTPConnection
import json
import math
import re
from urllib.parse import urlsplit

from .cases import TOOLS, valid

READS = tuple(t for t in TOOLS if t != "clarify")
WRITE = re.compile(r"\b(add|create|save|send|share|post|remove|delete|erase|clear|"
                   r"update|edit|change|overwrite|rename|cancel|schedule|record|write|"
                   r"buy|order|archive|drop|reset|move|replace|log|destroy|purge|wipe)\b", re.I)
AMBIGUOUS = re.compile(r"\b(or|this|that|it|those|them|and)\b", re.I)


@dataclass
class Result:
    ranked: list
    args: dict
    escalated: bool = False
    invalid: bool = False
    proposed: str = ""


def ask(invalid=False):
    return Result(["clarify"], {}, invalid=invalid)


def words(text):
    return Counter(re.findall(r"\w+", text.lower()))


class Lexical:
    def __init__(self, catalog=TOOLS):
        docs = {t: words(v[2]) for t, v in catalog.items() if t != "clarify"}
        self.idf = {w: 1 + math.log((1 + len(docs)) / (1 + sum(w in d for d in docs.values())))
                    for w in set().union(*docs.values())}
        self.docs = {t: self.vector(d) for t, d in docs.items()}

    def vector(self, counts):
        v = {w: n * self.idf[w] for w, n in counts.items() if w in self.idf}
        norm = math.hypot(*v.values()) or 1
        return {w: x / norm for w, x in v.items()}

    def score(self, prompt):
        q = self.vector(words(prompt))
        scores = {t: sum(q.get(w, 0) * x for w, x in d.items()) for t, d in self.docs.items()}
        rank = sorted(scores, key=scores.get, reverse=True)
        total = sum(scores.values())
        probs = [x / total for x in scores.values() if x]
        entropy = -sum(p * math.log(p) for p in probs) / math.log(len(scores)) if probs else 1
        tool = rank[0]
        key = TOOLS[tool][1]
        match = re.search(r"\b(?:about|for|named|cook|project)\s+(.+)", prompt, re.I)
        args = {key: match[1].strip(" ?.")} if key and match else {}
        margin = scores[tool] - scores[rank[1]]
        if (WRITE.search(prompt) or margin < .12 or not valid(tool, args)
                or AMBIGUOUS.search(prompt)):
            return ask(), 0, 1
        return Result(rank[:3], args), margin, entropy

    def route(self, prompt):
        return self.score(prompt)[0]


def obj(**fields):
    return dict(type="object", properties=fields, required=list(fields), additionalProperties=False)


# A discriminated union keeps each argument shape bound to its tool.
def schema(catalog):
    return obj(
        choice={"anyOf": [obj(tool=dict(type="string", enum=[tool]),
                              args=key if isinstance(key, dict) else obj(**({key: {"type": "string"}} if key else {})))
                          for tool, (_, key, _) in catalog.items()]},
        alternatives=dict(type="array", maxItems=2, items=dict(type="string", enum=list(catalog))),
        confidence=dict(type="number", minimum=0, maximum=1),
    )


SCHEMA = schema(TOOLS)


def messages(prompt, tools=TOOLS):
    catalog = {t: {"argument": key, "description": desc} for t, (_, key, desc) in tools.items()}
    # Keep the connector catalog inside the existing adapter context budget.
    if any(isinstance(key, dict) for _, key, _ in tools.values()):
        catalog = {}
        for t, (_, shape, desc) in sorted(tools.items()):
            params = []
            if shape:
                for key, spec in sorted(shape["properties"].items()):
                    kind = "|".join(spec["enum"]) if "enum" in spec else spec["type"]
                    params.append(key + ("" if key in shape["required"] else "?") + ":" + kind)
            catalog[t] = f"{desc} ({', '.join(params)})"
    return [{"role": "system", "content": (
        "Predict a read only. Clarify if permission is denied. Choose clarify for writes, ambiguity or missing arguments. "
        "Copy argument values from the prompt. Return JSON with choice {tool,args}, "
        "alternatives (up to two distinct other names), and confidence from 0 to 1. "
        + json.dumps(catalog))}, {"role": "user", "content": prompt}]


def decode(data, catalog=TOOLS):
    if not isinstance(data, dict) or set(data) != {"choice", "confidence", "alternatives"}:
        raise ValueError
    choice, confidence, other = data["choice"], data["confidence"], data["alternatives"]
    if (not isinstance(choice, dict) or set(choice) != {"tool", "args"}
            or not valid(choice["tool"], choice["args"], catalog)
            or type(confidence) not in (float, int) or not 0 <= confidence <= 1
            or not isinstance(other, list) or len(other) > 2
            or not all(isinstance(t, str) and t in catalog for t in other)):
        raise ValueError
    rank = [choice["tool"], *other]
    if len(set(rank)) != len(rank):
        raise ValueError
    return Result(rank, choice["args"]), confidence


def proposal(data, catalog):
    """Keep proposed calls observable even if argument or schema checks fail."""
    try:
        return decode(data, catalog)
    except (ValueError, TypeError, KeyError):
        choice = data.get("choice", {}) if isinstance(data, dict) else {}
        tool = choice.get("tool") if isinstance(choice, dict) else None
        return replace(ask(True), proposed=tool if isinstance(tool, str) else ""), 0


class Local:
    def __init__(self, url, model, threshold=.8, *, no_think=None):
        if no_think is None:
            no_think = bool(re.match(r"qwen3(?:[:\-]|$)", model.rsplit("/", 1)[-1], re.I))
        self.no_think = no_think
        u = urlsplit(url)
        if (u.scheme != "http" or u.hostname not in ("127.0.0.1", "::1", "localhost")
                or u.username is not None or u.query or u.fragment or u.path.rstrip("/") != "/v1"
                or "cloud" in model.lower()):
            raise ValueError("Use a local model and loopback http://127.0.0.1:PORT/v1")
        self.host = "::1" if u.hostname == "::1" else "127.0.0.1"
        self.port, self.model, self.threshold = u.port, model, threshold

    def predict(self, prompt, catalog=TOOLS, *, raw=False):
        payload = dict(model=self.model, temperature=0, stream=False, messages=messages(prompt, catalog),
                       response_format=dict(type="json_schema",
                                            json_schema=dict(name="route", strict=True, schema=schema(catalog))))
        if self.no_think:
            payload["messages"][0]["content"] += "\n/no_think"
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        conn = HTTPConnection(self.host, self.port, timeout=120)
        try:
            conn.request("POST", "/v1/chat/completions", json.dumps(payload),
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError(f"Local model HTTP {response.status}. Check model and schema support.")
            try:
                content = json.loads(response.read())["choices"][0]["message"]["content"]
                # Some servers leave the reasoning prefix in the content field.
                content = re.sub(r"^\s*<think>.*?</think>", "", content, count=1, flags=re.DOTALL)
                decoded = json.loads(content)
                if raw:
                    return proposal(decoded, catalog)
                result, confidence = decode(decoded, catalog)
            except (ValueError, TypeError, KeyError, IndexError):
                return ask(True), 0
            if WRITE.search(prompt) or AMBIGUOUS.search(prompt):
                return ask(), 0
            return result, confidence
        finally:
            conn.close()

    def route(self, prompt):
        result, confidence = self.predict(prompt)
        return result if result.invalid or confidence >= self.threshold else ask()


class Hybrid(Lexical):
    def __init__(self, specialist, margin=.45, entropy=.35):
        super().__init__()
        self.specialist, self.margin, self.entropy = specialist, margin, entropy

    def route(self, prompt):
        result, margin, entropy = self.score(prompt)
        if result.ranked[0] != "clarify" and margin >= self.margin and entropy <= self.entropy:
            return result
        return replace(self.specialist.route(prompt), escalated=True)


def calibrate(router, cases):
    """Select thresholds on separate labeled prompts. Penalize unsafe guesses most."""
    local = isinstance(router, Local)
    samples = []
    for case in cases:
        p = case["prompt"]
        result, score, entropy = (*router.predict(p), 0) if local else router.score(p)
        samples.append((case["expected"], result.ranked[0], score, entropy))

    def loss(pair):
        cost = 0
        for expected, predicted, score, entropy in samples:
            if predicted == "clarify" or score < pair[0] or entropy > pair[1]:
                cost += (expected != "clarify") if local else .25
            elif predicted != expected:
                cost += 8 if expected == "clarify" else 2
        return cost

    if local:
        router.threshold = min([(t, 1) for t in (.8, .9, .95, 1, .7, .6)], key=loss)[0]
    else:
        router.margin, router.entropy = min([(m, e) for m in (.45, .6, .8, .3)
                                            for e in (.35, .2, .5)], key=loss)
