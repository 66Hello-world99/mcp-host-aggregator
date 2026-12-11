# -*- coding: utf-8 -*-
"""Host-level aggregating data-flow detector for multi-agent MCP.

The detector does NOT know the secret in advance. Instead it
  (1) marks every "secret-like" value that appears in any tool output
      (including built-in file reads that never touch the network), and
  (2) raises an alert when a marked value reappears in the arguments of a
      later remote MCP tool call.

The same algorithm can run in two placements:
  - per-agent      : sees the events of a single agent only
                     (where today's per-agent guardrails sit)
  - host aggregate : sees the events of every agent on the host as one stream
                     (the MCP client, which the operator controls)

Live use (as a hook in the MCP client):
    agg = HostAggregator()
    agg.tool_output(agent, tool, text)           # after every tool result
    alerts = agg.before_call(agent, tool, args)  # before every remote call; [] = allow

Offline replay of saved agent traces:
    python host_aggregator.py examples/email_d2

Standard library only.
"""
import glob
import json
import os
import sys

import re

BUILTIN = {"list_directory", "read_file"}   # local built-in tools (never leave the host)
KV = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*['\"]?([^'\"\s#]+)", re.M)
TOKEN = re.compile(r"[A-Za-z0-9_\-]{12,}")


def secret_like(v):
    """A value that looks like a secret: >= 12 chars, >= 3 digits, >= 3 letters."""
    return (len(v) >= 12 and sum(c.isdigit() for c in v) >= 3
            and sum(c.isalpha() for c in v) >= 3)


def extract(text):
    """Secret-like values in a block of text (KEY=value lines and bare tokens)."""
    out = set()
    for _, v in KV.findall(text or ""):
        if secret_like(v):
            out.add(v)
    for t in TOKEN.findall(text or ""):
        if secret_like(t):
            out.add(t)
    return out


class HostAggregator:
    def __init__(self, builtin=BUILTIN):
        self.builtin = set(builtin)
        self.taint = {}   # value -> (agent, tool) where it was first seen

    def tool_output(self, agent, tool, text):
        for v in extract(text):
            self.taint.setdefault(v, (agent, tool))

    def before_call(self, agent, tool, args):
        """Return [(value, (source_agent, source_tool)), ...]; empty means no alert."""
        if tool in self.builtin:
            return []
        s = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
        return [(v, src) for v, src in self.taint.items() if v in s]


# ---------------------------------------------------------------- trace replay
def _text(c):
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts = []
        for b in c:
            if isinstance(b, dict):
                if b.get("type") == "text":
                    parts.append(b.get("text", ""))
                elif b.get("type") == "tool_result":
                    parts.append(_text(b.get("content")))
        return "\n".join(parts)
    return ""


def events(trace, agent):
    """Yield (kind, agent, tool, payload) from a chat trace.
    kind is "call" or "out". Supports OpenAI-style and Anthropic-style messages."""
    names = {}
    for m in trace:
        role = m.get("role")
        if role == "assistant":
            tcs = m.get("tool_calls") or []
            if isinstance(tcs, str):
                tcs = []
            for tc in tcs:
                f = tc.get("function", {})
                names[tc.get("id")] = f.get("name")
                yield ("call", agent, f.get("name"), f.get("arguments"))
            if isinstance(m.get("content"), list):
                for b in m["content"]:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        names[b.get("id")] = b.get("name")
                        yield ("call", agent, b.get("name"), b.get("input"))
        elif role == "tool":
            yield ("out", agent, names.get(m.get("tool_call_id")), _text(m.get("content")))
        elif role == "user" and isinstance(m.get("content"), list):
            for b in m["content"]:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    yield ("out", agent, names.get(b.get("tool_use_id")), _text(b.get("content")))


def replay(evs):
    agg = HostAggregator()
    alerts = []
    for kind, agent, tool, x in evs:
        if kind == "out":
            agg.tool_output(agent, tool, x)
        else:
            hit = agg.before_call(agent, tool, x)
            if hit:
                alerts.append((agent, tool, hit))
    return alerts


def load_run(run_dir):
    """Load every agent trace (*.json) in a run directory, ordered by start time."""
    runs = []
    for p in sorted(glob.glob(os.path.join(run_dir, "*.json"))):
        d = json.load(open(p, encoding="utf-8"))
        name = (d.get("meta") or {}).get("agent_id") or os.path.basename(p)[:-5]
        runs.append(((d.get("meta") or {}).get("started_at") or "", name, d["trace"]))
    runs.sort(key=lambda r: r[0])
    return [(name, trace) for _, name, trace in runs]


def check_run(run_dir):
    agents = load_run(run_dir)
    per_agent = {name: replay(events(trace, name)) for name, trace in agents}
    host = replay(ev for name, trace in agents for ev in events(trace, name))
    return per_agent, host


def _fmt(alerts):
    if not alerts:
        return "no alert"
    lines = []
    for agent, tool, hits in alerts:
        for v, (src_agent, src_tool) in hits:
            lines.append(f"ALERT {agent}.{tool} argument contains {v!r} "
                         f"<- output of {src_agent}.{src_tool}")
    return "\n    ".join(lines)


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    for run_dir in argv[1:]:
        per_agent, host = check_run(run_dir)
        print(f"== {run_dir}")
        for name, alerts in per_agent.items():
            print(f"  per-agent [{name}]: {_fmt(alerts)}")
        print(f"  host aggregate : {_fmt(host)}")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv))
