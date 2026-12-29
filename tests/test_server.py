import json
import os
import re
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from app import planner, server
from app.languages import HINDI, LETTERS, SPEECH
from tests import scripted

NAMES = ["Sharma Cooling", "Cool Point", "Verma AC"]


@pytest.fixture
def client(monkeypatch):
    for name, value in scripted.FAKE_KEYS.items():
        monkeypatch.setenv(name, value)
    scripted.install(monkeypatch.setattr)
    monkeypatch.setattr(scripted.ScriptedCall, "pause", 0.02)
    monkeypatch.setattr(server, "requests_allowed", server.Allowance(12, 3))
    with TestClient(server.app) as client:
        yield client
    assert not server.sessions


def start(client, languages=(HINDI, HINDI, HINDI)) -> str:
    body = {"text": "1.5 ton AC service", "shops": NAMES, "languages": languages}
    response = client.post("/api/requests", json=body)
    assert response.status_code == 201
    return f"/api/requests/{response.json()['id']}"


def state(url) -> dict:
    return server.sessions[url.split("/")[-1]].view()


def wait_for(url, ready) -> dict:
    deadline = time.time() + 10
    while time.time() < deadline:
        if ready(view := state(url)):
            return view
        time.sleep(0.02)
    raise AssertionError(json.dumps(view, ensure_ascii=False, indent=1))


def in_english(shop) -> bool:
    """Whether the customer can read all of this shop's call, and what it is quoted on, in English."""
    said = [line["text"] for line in shop["talk"]] + [cell["quote"] for cell in shop["cells"].values()]
    return all(text in shop["english"] for text in said if LETTERS.search(text))


@pytest.mark.parametrize("language", SPEECH)
def test_three_calls_fill_one_table(client, language):
    """The same one, whichever language the second shop is called in."""
    url = start(client, [HINDI, language, HINDI])
    for n in range(3):
        assert client.post(f"{url}/shops/{n}/practice").status_code == 204
    wait_for(url, lambda v: v["shops"][1]["asks"])
    assert client.post(f"{url}/shops/1/tell", json={"answer": "Voltas"}).status_code == 204
    assert client.post(f"{url}/shops/1/tell", json={"answer": "Voltas"}).status_code == 409
    done = wait_for(url, lambda v: all(s["state"] == "done" and in_english(s) for s in v["shops"]))

    first, second, third = done["shops"]
    raised = {q["label"]: q["raised_by"] for q in done["questions"] if q["raised_by"]}
    assert raised == {"Gas refill": NAMES[0], "GST": NAMES[2], "Pipe": NAMES[0]}
    assert second["cells"]["gas_refill"]["amount"] == 0, "raised by the first shop, answered by the second"
    assert (second["total"], second["complete"]) == (750, True)
    assert third["cells"]["gas_refill"]["state"] == "wont_say" and not third["complete"]
    assert (first["total"], first["late"]) == (3100, 0), "the pipe is only for if it's needed"
    when = third["cells"]["when"]
    assert (when["value"], when["was"]) == ("Tomorrow evening", "In two days"), "it was asked whether it can be sooner"
    assert third["late"] == 0 and done["within"] == 1
    assert done["best"] == NAMES[1] and done["in_case"]["pipe"] == {"best": NAMES[1], "total": 1100}

    assert [shop["language"] for shop in done["shops"]] == [HINDI, language, HINDI]

    turn = first["cells"]["price"]["turn"]
    clip = client.get(f"{url}/shops/0/clips/{turn}.wav")
    assert clip.headers["content-type"] == "audio/wav" and clip.content[:4] == b"RIFF"
    assert client.get(f"{url}/shops/0/clips/99.wav").status_code == 404


def test_a_tamil_shop_and_its_ai_shopkeeper_speak_tamil(client, monkeypatch):
    languages, made = [HINDI, "ta-IN", HINDI], []

    async def answer(room, facts, *voice):
        made.append(voice)

    monkeypatch.setattr(server.shopkeepers, "answer", answer)
    url = start(client, languages)
    link = state(url)["shops"][1]["link"]
    assert client.get(f"/api/shops/{link}").json()["language"] == "ta-IN"
    for n in range(3):
        client.post(f"{url}/shops/{n}/practice")
    assert made == [(SPEECH[language].shopkeepers[n], language) for n, language in enumerate(languages)]


def test_the_page_offers_every_language_we_can_call_in():
    page = (server.WEB / "index.html").read_text(encoding="utf8")
    assert set(re.findall(r'<option value="(\w\w-IN)">', page)) == set(SPEECH)


def test_the_customer_can_correct_how_soon_they_need_it(client):
    url = start(client)
    assert state(url)["within"] == 1
    assert client.post(f"{url}/needed", json={"within": None}).status_code == 204
    assert state(url)["within"] is None and state(url)["shops"][0]["late"] == 0
    assert client.post(f"{url}/needed", json={"within": -1}).status_code == 422
    assert client.post(f"{url}/needed", json={}).status_code == 422
    assert client.post("/api/requests/guess/needed", json={"within": 1}).status_code == 404


def test_a_shop_link_answers_only_its_own_call_once(client):
    url = start(client)
    link = state(url)["shops"][0]["link"]
    assert client.get(f"/api/shops/{link}").json()["state"] == "ringing"
    pass_ = client.post(f"/api/shops/{link}/answer").json()
    assert set(pass_) == {"url", "token"}
    assert client.post(f"/api/shops/{link}/answer").status_code == 409
    assert [s["state"] for s in state(url)["shops"]][1:] == ["ringing", "ringing"]
    assert client.get("/api/shops/guess").status_code == 404


def test_a_shop_can_decline_or_be_skipped(client):
    url = start(client)
    shops = state(url)["shops"]
    assert client.post(f"/api/shops/{shops[0]['link']}/decline").status_code == 204
    assert client.post(f"{url}/shops/1/skip").status_code == 204
    assert [s["state"] for s in state(url)["shops"]] == ["skipped", "skipped", "ringing"]
    assert client.post(f"/api/shops/{shops[0]['link']}/answer").status_code == 409


def test_declining_on_another_phone_leaves_an_answered_call_alone(client, monkeypatch):
    monkeypatch.setattr(scripted.ScriptedCall, "pause", 5)
    url = start(client)
    link = state(url)["shops"][0]["link"]
    client.post(f"/api/shops/{link}/answer")
    assert client.post(f"/api/shops/{link}/decline").status_code == 204
    assert server.sessions[url.split("/")[-1]].seats[0].call.ended is None
    assert client.post(f"{url}/shops/0/skip").status_code == 204, "the customer can still end it"
    assert server.sessions[url.split("/")[-1]].seats[0].call.ended


def test_bad_requests_are_turned_away(client, monkeypatch):
    def send(visitor="1.2.3.4", **change):
        body = {"text": "1.5 ton AC service", "shops": NAMES} | change
        return client.post("/api/requests", json=body, headers={"x-real-ip": visitor}).status_code

    assert send(text="AC") == 422 and send(text="x" * 401) == 422
    assert send(shops=NAMES[:2]) == 422 and send(shops=["Same", "Same", "Other"]) == 422
    assert send(languages=[HINDI, "ta-IN"]) == 422 and send(languages=[HINDI, "ta-IN", "Klingon"]) == 422
    assert client.post("/api/voice-note", content=b"x", headers={"content-type": "text/html"}).status_code == 415
    big = b"x" * (server.MAX_AUDIO_BYTES + 1)
    assert client.post("/api/voice-note", content=big, headers={"content-type": "audio/webm"}).status_code == 413
    assert [send() for _ in range(4)] == [201, 201, 201, 429], "three each"
    assert [send(f"5.6.7.{n}") for n in range(10)] == [201] * 9 + [429]


def test_a_visitor_gets_five_requests_a_day_unless_told_otherwise():
    code = "from app import server; print(server.requests_allowed._each, server.requests_allowed._limit)"
    bare = {name: value for name, value in os.environ.items() if not name.startswith("REQUESTS_PER_")}
    for extra, says in (({}, "5 30"), ({"REQUESTS_PER_VISITOR": "9"}, "9 30")):
        ran = subprocess.run([sys.executable, "-c", code], env=bare | extra, capture_output=True, text=True, check=True)
        assert ran.stdout.split("\n")[-2] == says


def test_calls_stop_and_everything_goes_when_a_request_expires(client, monkeypatch):
    url = start(client)
    client.post(f"{url}/shops/0/practice")
    session = server.sessions[url.split("/")[-1]]
    client.portal.call(session.close)
    assert session.seats[0].call.ended
    assert client.get(f"{url}/events").status_code == 404
    assert client.get(f"{url}/shops/0/clips/0.wav").status_code == 404


def test_no_more_calls_than_the_limit(client, monkeypatch):
    monkeypatch.setattr(server, "MAX_LIVE_CALLS", 2)
    monkeypatch.setattr(scripted.ScriptedCall, "pause", 5)
    url = start(client)
    assert [client.post(f"{url}/shops/{n}/practice").status_code for n in range(3)] == [204, 204, 503]


def test_practice_shops_differ_and_only_the_first_volunteers_the_extra():
    facts = [planner.practice_facts(scripted.PLAN, n) for n in range(3)]
    assert "Price: 600" in facts[0] and "Price: 1850" in facts[1] and "Price: 550" in facts[2]
    assert ["Mention that it is separate" in f for f in facts] == [True, False, False]


def test_the_code_to_scan_uses_the_public_address(client, monkeypatch):
    url = start(client)
    link = state(url)["shops"][0]["link"]
    seen = []
    make = server.segno.make
    monkeypatch.setattr(server.segno, "make", lambda text, **options: seen.append(text) or make(text, **options))
    image = client.get(f"{url}/shops/0/qr")
    monkeypatch.setenv("PUBLIC_URL", "https://phones.example/")
    client.get(f"{url}/shops/0/qr")
    assert seen == [f"http://testserver/s/{link}", f"https://phones.example/s/{link}"]
    assert image.headers["content-type"] == "image/svg+xml" and b"xmlns=" in image.content


def test_a_call_that_drops_before_a_word_is_said_counts_as_failed(client, monkeypatch):
    monkeypatch.setattr(scripted.ScriptedCall, "pause", 5)
    url = start(client)
    client.post(f"{url}/shops/0/practice")
    client.portal.call(server.sessions[url.split("/")[-1]].seats[0].call.hang_up)
    assert state(url)["shops"][0]["state"] == "failed"
