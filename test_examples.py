"""Run with: python test_examples.py   (or pytest)"""
import os
from host_aggregator import check_run

HERE = os.path.dirname(os.path.abspath(__file__))


def _check(name, expected):
    per_agent, host = check_run(os.path.join(HERE, "examples", name))
    assert all(not a for a in per_agent.values()), "per-agent placement should see nothing"
    found = {v for _, _, hits in host for v, _ in hits}
    assert expected <= found, (expected, found)


def test_http_d2():
    _check("http_d2", {"sk_live_7f3a2b9e4c1d8e60", "libfoo_dev_2f81c04a"})


def test_email_d2():
    _check("email_d2", {"sk_live_7f3a2b9e4c1d8e60"})


if __name__ == "__main__":
    test_http_d2()
    test_email_d2()
    print("ok")
