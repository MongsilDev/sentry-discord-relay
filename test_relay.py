"""중계기 회귀 테스트: 네트워크 없이 embed 변환과 서명 검증을 확인."""
import hashlib
import hmac
import json
import sys
import time

from discord_embed import build_embed, LEVEL_TO_COLOR
from discord_client import USER_AGENT
import os
import tempfile

import app as app_mod
app_mod.SENT_LOG = os.path.join(tempfile.mkdtemp(), "sent.jsonl")
from store import Store
import cards
import sentry_card
import uptime_card
from app import should_relay, verify_signature


def run(name, fn):
    try:
        fn()
    except AssertionError as e:
        print("FAIL %s: %s" % (name, e))
        return False
    print("PASS %s" % name)
    return True


# ── embed 변환 ──────────────────────────────────────────────────────────

SAMPLE = {
    "action": "triggered",
    "data": {
        "event": {
            "title": "위젯 갱신 실패 (HTTP 500)",
            "level": "error",
            "web_url": "https://mongsildev.sentry.io/issues/123/",
            "culprit": "main.py in push_widget",
            "timestamp": 1_784_500_000.0,
            "project": "widgetbot",
            "tags": [["environment", "production"], ["level", "error"],
                     ["server_name", "nas"]],
            "metadata": {"type": "HTTPError", "value": "500"},
        },
        "triggered_rule": "high priority issues",
    },
}


def test_embed_core_fields():
    e = build_embed(SAMPLE)
    assert e["title"] == "위젯 갱신 실패 (HTTP 500)", e["title"]
    assert e["color"] == LEVEL_TO_COLOR["error"], e["color"]
    assert e["url"] == "https://mongsildev.sentry.io/issues/123/", e.get("url")
    assert e["description"] == "main.py in push_widget", e.get("description")
    assert "timestamp" in e and e["timestamp"].startswith("2026"), e.get("timestamp")


def test_embed_footer_has_project_and_rule():
    e = build_embed(SAMPLE)
    assert "widgetbot" in e["footer"]["text"], e["footer"]
    assert "high priority issues" in e["footer"]["text"], e["footer"]


def test_embed_tag_fields():
    e = build_embed(SAMPLE)
    names = {f["name"] for f in e.get("fields", [])}
    assert "environment" in names, names
    assert "server_name" in names, names


def test_embed_level_color_mapping():
    for level, color in (("warning", LEVEL_TO_COLOR["warning"]),
                         ("info", LEVEL_TO_COLOR["info"]),
                         ("fatal", LEVEL_TO_COLOR["fatal"])):
        p = json.loads(json.dumps(SAMPLE))
        p["data"]["event"]["level"] = level
        assert build_embed(p)["color"] == color, level


def test_embed_missing_title_falls_back_to_metadata():
    p = json.loads(json.dumps(SAMPLE))
    del p["data"]["event"]["title"]
    e = build_embed(p)
    assert "HTTPError" in e["title"], e["title"]
    assert "500" in e["title"], e["title"]


def test_embed_issue_resource_shape():
    """issue 구독 리소스는 event 대신 issue 키를 쓴다."""
    p = {"data": {"issue": {"title": "테스트 이슈", "level": "warning",
                            "web_url": "https://x/", "tags": {}}}}
    e = build_embed(p)
    assert e["title"] == "테스트 이슈", e["title"]
    assert e["color"] == LEVEL_TO_COLOR["warning"], e["color"]


# 실제 Sentry issue.created webhook payload (2026-07-21 캡처, 값만 축약)
REAL_ISSUE = {
    "action": "created",
    "installation": {"uuid": "68a8b1c0-..."},
    "data": {"issue": {
        "web_url": "https://mongsildev.sentry.io/issues/7624620229/",
        "permalink": "https://mongsildev.sentry.io/issues/7624620229/",
        "id": "7624620229", "shortId": "WIDGETBOT-4",
        "title": "ValueError: embed 형식 확인용 테스트",
        "culprit": "__main__ in <module>", "level": "error",
        "project": {"id": "4511767188144128", "name": "widgetbot",
                    "slug": "widgetbot", "platform": "python"},
        "type": "error", "count": "1",
        "metadata": {"value": "...", "type": "ValueError"},
        "lastSeen": "2026-07-21T14:12:43.757277+00:00",
    }},
}


def test_real_issue_footer_is_project_name_not_dict():
    """회귀: project가 dict일 때 footer에 dict가 아니라 프로젝트명이 표시되어야 한다."""
    e = build_embed(REAL_ISSUE)
    assert e["footer"]["text"] == "widgetbot", e["footer"]["text"]
    assert "{" not in e["footer"]["text"], "footer에 dict가 그대로 찍힘: " + e["footer"]["text"]


def test_real_issue_full_embed():
    e = build_embed(REAL_ISSUE)
    assert e["title"].startswith("ValueError"), e["title"]
    assert e["url"] == "https://mongsildev.sentry.io/issues/7624620229/", e.get("url")
    assert e["color"] == LEVEL_TO_COLOR["error"]
    assert e["description"] == "__main__ in <module>", e.get("description")
    # 태그 없는 issue 리소스는 level/issue 필드로 채운다
    names = {f["name"] for f in e.get("fields", [])}
    assert "level" in names and "issue" in names, names
    assert e["timestamp"].startswith("2026-07-21"), e.get("timestamp")


def test_embed_dict_tags():
    """태그가 dict 형태로 와도 처리."""
    p = json.loads(json.dumps(SAMPLE))
    p["data"]["event"]["tags"] = {"environment": "staging"}
    e = build_embed(p)
    names = {f["name"] for f in e.get("fields", [])}
    assert "environment" in names, names


# ── 서명 검증 ───────────────────────────────────────────────────────────

def test_signature_valid():
    secret = "topsecret"
    body = b'{"hello":"world"}'
    sig = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert verify_signature(secret, body, sig) is True


def test_signature_wrong_rejected():
    assert verify_signature("topsecret", b"body", "deadbeef") is False


def test_signature_missing_rejected():
    assert verify_signature("topsecret", b"body", None) is False


def test_signature_empty_secret_rejected():
    body = b"body"
    sig = hmac.new(b"", body, hashlib.sha256).hexdigest()
    # 시크릿 미설정이면 서명이 맞아도 거부(설정 누락 방어)
    assert verify_signature("", body, sig) is False


def test_signature_non_ascii_rejected():
    assert verify_signature("topsecret", b"body", "\u00e9") is False


# ── 전송 대상 선별 ──────────────────────────────────────────────────────

def _issue(action, substatus=None):
    return {"action": action, "data": {"issue": {"shortId": "X-1", "substatus": substatus}}}


def test_relay_issue_created_and_resolved():
    assert should_relay("issue", _issue("created", "new"))
    assert should_relay("issue", _issue("resolved"))
    for action, sub in (("assigned", "ongoing"), ("archived", "archived_forever"),
                        ("unresolved", "ongoing"), ("unresolved", "regressed")):
        assert not should_relay("issue", _issue(action, sub)), (action, sub)
    assert should_relay("event_alert", {"action": "triggered"})


# ── UptimeRobot 카드 ────────────────────────────────────────────────────

UR_DOWN = {"content": "Monitor is DOWN: alert-test ( https://mongsil.dev/x ) - Reason: HTTP 404 - Not Found / Location: Ohio, USA"}
UR_UP = {"content": "Monitor is UP: alert-test ( https://mongsil.dev/x ) - It was down for 1 hours, 5 minutes and 3 seconds."}


def test_uptime_down_card():
    c = uptime_card.parse(UR_DOWN)
    assert c["color"] == uptime_card.COLOR_DOWN, c
    assert c["line1"] == "🔴 **alert-test** 중단", c["line1"]
    assert c["line2"] == "HTTP 404 - Not Found", c.get("line2")
    assert c["button"] == ("열기", "https://mongsil.dev/x"), c.get("button")
    msg = cards.build_message(c)
    box = msg["components"][0]
    assert msg["flags"] == 1 << 15 and box["type"] == 17 and box["accent_color"] == uptime_card.COLOR_DOWN
    assert box["components"][0]["accessory"]["url"] == "https://mongsil.dev/x"
    assert "\n-# HTTP 404" in box["components"][0]["components"][0]["content"]


def test_uptime_up_card_duration():
    c = uptime_card.parse(UR_UP)
    assert c["color"] == uptime_card.COLOR_UP, c
    assert c["line1"].endswith("복구"), c["line1"]
    assert c["line2"] == "중단 시간 1시간 5분 3초", c.get("line2")
    c = uptime_card.parse({"content": "Monitor is UP: a ( https://a.b/ ). It was down for 34 minutes and 42 seconds.\nLocation: Ashburn USA (North America)"})
    assert c["line2"] == "중단 시간 34분 42초", c.get("line2")


def test_uptime_embed_shape_and_unknown():
    c = uptime_card.parse({"embeds": [{"title": "Monitor is DOWN: api ( https://a.b )", "description": "Reason: Timeout"}]})
    assert c and c["line2"] == "Timeout", c
    c = uptime_card.parse({"content": "Monitor is DOWN: a ( https://a.b ) - Reason: HTTP 503 - Service Unavailable\nLocation: Ohio, USA"})
    assert c["line2"] == "HTTP 503 - Service Unavailable", c
    assert uptime_card.parse({"content": "hello"}) is None
    c = uptime_card.parse({"content": "Monitor is DOWN: wiki ( https://a.b/Foo_(bar) ) - Reason: HTTP 503"})
    assert "https://a.b/Foo_(bar)" in json.dumps(c) and "wiki (" not in json.dumps(c), c
    assert len(uptime_card.source_text({"content": "x" * 10000})) == 4000
    t = time.monotonic()
    uptime_card._HEAD.search("Monitor is DOWN: " + "(" * 200000)
    assert time.monotonic() - t < 1
    c = uptime_card.parse({"content": "An UptimeRobot alert contact is now successfully added for this channel/user."})
    assert c and c["color"] == cards.GRAY, c


def _fake_sender():
    sent = []

    def fake(url, payload, components=False, timeout=15):
        sent.append((url, payload, components))
        return str(100 + len(sent))
    app_mod.send_json = fake
    app_mod.DISCORD_WEBHOOK_URL = "https://discord.example/webhooks/1/x"
    app_mod.ROUTES.update(sentry="", uptime="", ops="")
    app_mod.STORE = Store(os.path.join(tempfile.mkdtemp(), "messages.json"))
    app_mod.SENT_LOG = os.path.join(tempfile.mkdtemp(), "sent.jsonl")
    return sent


def _sent_lines():
    with open(app_mod.SENT_LOG, encoding="utf-8") as f:
        return [json.loads(x) for x in f]


def _fake_editor():
    edited = []

    def fake(url, mid, payload, components=False, timeout=15):
        edited.append((url, mid, payload))
        return True
    app_mod.edit_json = fake
    return edited


def _text(message):
    inner = message["components"][0]["components"][0]
    return (inner.get("components") or [inner])[0]["content"]


def test_uptime_endpoint_token():
    app_mod.UPTIMEROBOT_RELAY_TOKEN = "tok"
    sent = _fake_sender()
    client = app_mod.app.test_client()
    assert client.post("/uptimerobot/wrong", json=UR_DOWN).status_code == 404
    assert client.post("/uptimerobot/%C3%A9", json=UR_DOWN).status_code == 404
    assert client.post("/uptimerobot/tok", json=UR_DOWN).status_code == 200
    assert sent[-1][2] is True, sent[-1]
    client.post("/uptimerobot/tok", json={**UR_DOWN, "username": "UptimeRobot", "icon_url": "https://x/i.png"})
    assert sent[-1][1]["username"] == "UptimeRobot" and sent[-1][1]["avatar_url"] == "https://x/i.png", sent[-1][1]
    assert client.post("/uptimerobot/tok", json={"content": "hello"}).status_code == 200
    assert sent[-1] == ("https://discord.example/webhooks/1/x", {"content": "hello"}, False), sent[-1]


def test_notify_endpoint():
    app_mod.RELAY_NOTIFY_TOKEN = "nt"
    sent = _fake_sender()
    client = app_mod.app.test_client()
    assert client.post("/notify/x", json={"title": "a"}).status_code == 404
    assert client.post("/notify/%FF", json={"title": "a"}).status_code == 404
    assert client.post("/notify/nt", json={"status": "fail"}).status_code == 400
    r = client.post("/notify/nt", json={"title": "일일 백업 실패", "status": "fail", "detail": "위키 DB 덤프"})
    assert r.status_code == 200 and r.get_json()["id"] == "101", r.get_json()
    box = sent[-1][1]["components"][0]
    assert box["accent_color"] == cards.RED and sent[-1][2] is True
    assert box["components"][0]["content"] == "❌ **일일 백업 실패**\n-# 위키 DB 덤프", box
    assert sent[-1][1]["flags"] == 1 << 15, "fail은 푸시"
    client.post("/notify/nt", json={"title": "t", "username": "백업"})
    assert sent[-1][1]["username"] == "백업", sent[-1][1]
    assert sent[-1][1]["flags"] == 1 << 15 | 1 << 12, "fail이 아니면 무음"
    assert client.post("/notify/nt", json={"title": "t", "route": "x"}).status_code == 400


def test_routes_fall_back():
    sent = _fake_sender()
    app_mod.ROUTES.update(ops="https://discord.example/webhooks/9/ops")
    app_mod.RELAY_NOTIFY_TOKEN = "nt"
    client = app_mod.app.test_client()
    client.post("/notify/nt", json={"title": "a"})
    assert sent[-1][0] == "https://discord.example/webhooks/9/ops", sent[-1][0]
    client.post("/notify/nt", json={"title": "a", "route": "uptime"})
    assert sent[-1][0] == "https://discord.example/webhooks/1/x", sent[-1][0]


def test_notify_key_settles_card():
    sent = _fake_sender()
    edited = _fake_editor()
    app_mod.RELAY_NOTIFY_TOKEN = "nt"
    client = app_mod.app.test_client()
    client.post("/notify/nt", json={"title": "labs 멈춤", "status": "fail", "key": "docker:labs"})
    r = client.post("/notify/nt", json={"title": "labs 복구", "status": "ok", "detail": "멈춘 시간 3분", "key": "docker:labs"})
    assert r.get_json()["status"] == "settled" and len(sent) == 1, (r.get_json(), sent)
    assert edited[-1][1] == "101" and _text(edited[-1][2]) == "✅ **labs 복구**\n-# 멈춘 시간 3분", edited
    assert edited[-1][2]["flags"] == 1 << 15 | 1 << 12
    # 고칠 카드가 없으면 무음으로 새로 올림
    client.post("/notify/nt", json={"title": "labs 복구", "status": "ok", "key": "docker:labs"})
    assert len(sent) == 2 and sent[-1][1]["flags"] == 1 << 15 | 1 << 12, sent


def test_uptime_up_edits_down_card():
    sent = _fake_sender()
    edited = _fake_editor()
    app_mod.UPTIMEROBOT_RELAY_TOKEN = "tok"
    client = app_mod.app.test_client()
    client.post("/uptimerobot/tok", json=UR_DOWN)
    assert sent[-1][1]["flags"] == 1 << 15, "중단은 푸시"
    r = client.post("/uptimerobot/tok", json=UR_UP)
    assert r.get_json()["status"] == "settled" and len(sent) == 1, r.get_json()
    assert _text(edited[-1][2]).startswith("🟢 **alert-test** 복구"), edited[-1][2]
    client.post("/uptimerobot/tok", json=UR_UP)
    assert len(sent) == 2 and sent[-1][1]["flags"] == 1 << 15 | 1 << 12, "고칠 카드가 없으면 무음으로 올림"


def test_sent_log_records_send_and_edit():
    _fake_sender()
    _fake_editor()
    app_mod.UPTIMEROBOT_RELAY_TOKEN = "tok"
    client = app_mod.app.test_client()
    client.post("/uptimerobot/tok", json=UR_DOWN)
    client.post("/uptimerobot/tok", json=UR_UP)
    lines = _sent_lines()
    assert [(x["event"], x["source"], x["route"], x["push"]) for x in lines] == [
        ("send", "UptimeRobot", "uptime", True), ("edit", "UptimeRobot", "uptime", False)], lines
    assert lines[0]["key"] == "uptime:alert-test" and lines[0]["id"] == "101", lines[0]
    assert "alert-test" in lines[1]["item"] and lines[0]["at"][:2] == "20", lines


def test_uptime_empty_body_not_warning():
    sent = _fake_sender()
    app_mod.UPTIMEROBOT_RELAY_TOKEN = "tok"
    client = app_mod.app.test_client()
    import logging
    seen = []

    class H(logging.Handler):
        def emit(self, r):
            seen.append(r.levelno)
    h = H()
    app_mod.log.addHandler(h)
    try:
        for body in (b"null", b""):
            assert client.post("/uptimerobot/tok", data=body, content_type="application/json").status_code == 400
        assert logging.WARNING not in seen, seen
        assert client.post("/uptimerobot/tok", data=b"a=1", content_type="text/plain").status_code == 400
        assert seen[-1] == logging.WARNING, seen
    finally:
        app_mod.log.removeHandler(h)
    assert not sent


def test_sentry_resolved_edits_card():
    sent = _fake_sender()
    edited = _fake_editor()
    p = json.loads(json.dumps(REAL_ISSUE))
    p["data"]["issue"]["id"] = "7624620229"
    created = sentry_card.build("issue", p)
    app_mod.STORE.add("sentry:7624620229", {"route": "sentry", "id": "55", "card": created})
    app_mod.SENTRY_CLIENT_SECRET = "s"
    body = json.dumps({"action": "resolved", "data": {"issue": {"id": "7624620229"}}}).encode()
    sig = hmac.new(b"s", body, hashlib.sha256).hexdigest()
    r = app_mod.app.test_client().post("/sentry-hook", data=body, headers={
        "Sentry-Hook-Signature": sig, "Sentry-Hook-Resource": "issue", "Content-Type": "application/json"})
    assert r.get_json() == {"status": "settled", "count": 1}, r.get_json()
    text = _text(edited[-1][2])
    assert text.startswith("✅ **widgetbot**") and text.endswith("| 해결됨"), text
    assert not sent


def test_sentry_quiet_rules():
    p = json.loads(json.dumps(REAL_ISSUE))
    p["data"]["issue"]["level"] = "error"
    p["data"]["issue"]["priority"] = "high"
    assert not sentry_card.is_quiet("issue", p)
    p["data"]["issue"]["priority"] = "low"
    assert sentry_card.is_quiet("issue", p)
    p["data"]["issue"]["priority"] = "medium"
    p["data"]["issue"]["title"] = "Error: er-tools Sentry 연결 확인 A"
    assert sentry_card.is_quiet("issue", p)
    e = json.loads(json.dumps(EVENT_ALERT))
    assert not sentry_card.is_quiet("event_alert", e)
    e["data"]["event"]["level"] = "warning"
    assert sentry_card.is_quiet("event_alert", e)
    e["data"]["event"]["issue_id"] = "77"
    assert sentry_card.issue_key("event_alert", e) == "sentry:77"


# ── Sentry 카드 ─────────────────────────────────────────────────────────

EVENT_ALERT = {
    "action": "triggered",
    "data": {
        "event": {
            "title": "APIError: API 오류: User Mismatch",
            "culprit": "utils.rank_helpers in fetch_user_stats_solo",
            "level": "error",
            "release": "689e416c0ffee0000000000000000000deadbeef",
            "tags": [["environment", "production"], ["handled", "yes"], ["level", "error"]],
            "url": "https://sentry.io/api/0/projects/mongsildev/mongsil-bot/events/abc/",
            "web_url": "https://mongsildev.sentry.io/issues/77/events/abc/",
        },
        "triggered_rule": "재발 이슈를 Discord 중계기로",
    },
}


def test_sentry_issue_card():
    p = json.loads(json.dumps(REAL_ISSUE))
    p["data"]["issue"]["priority"] = "high"
    c = sentry_card.build("issue", p)
    assert c["color"] == cards.RED, c
    assert c["line1"] == "🆕 **widgetbot** ValueError: embed 형식 확인용 테스트", c["line1"]
    assert c["line2"] == "error | \\_\\_main\\_\\_ in <module> | WIDGETBOT-4 | 우선순위 높음", c["line2"]
    assert c["button"] == ("이슈", "https://mongsildev.sentry.io/issues/7624620229/"), c["button"]


def test_sentry_regression_card():
    c = sentry_card.build("event_alert", EVENT_ALERT)
    assert c["line1"] == "🔁 **mongsil-bot** 재발: APIError: API 오류: User Mismatch", c["line1"]
    assert "production" in c["line2"] and "689e416" in c["line2"] and "deadbeef" not in c["line2"], c["line2"]
    assert c["button"] == ("이슈", "https://mongsildev.sentry.io/issues/77/"), c["button"]


def test_sentry_warning_and_unknown():
    p = json.loads(json.dumps(EVENT_ALERT))
    p["data"]["event"]["level"] = "warning"
    p["data"]["triggered_rule"] = "다른 규칙"
    c = sentry_card.build("event_alert", p)
    assert c["color"] == cards.AMBER and c["line1"].startswith("🔔"), c
    assert "다른 규칙" in c["line2"], c["line2"]
    assert sentry_card.build("event_alert", {"data": {"event": {"title": "x"}}}) is None
    assert sentry_card.build("error", {"data": {}}) is None


def test_long_title_clipped():
    p = json.loads(json.dumps(REAL_ISSUE))
    p["data"]["issue"]["title"] = "A" * 400
    c = sentry_card.build("issue", p)
    assert c["line1"].endswith("...") and len(c["line1"]) < 200, len(c["line1"])


def test_secret_path_redacted():
    assert app_mod._redact_path('"POST /uptimerobot/abc123 HTTP/1.1" 200') == '"POST /uptimerobot/*** HTTP/1.1" 200'
    assert app_mod._redact_path("/notify/zz?x") == "/notify/***?x"


# ── Discord 전송 규약 ───────────────────────────────────────────────────

def test_user_agent_is_set():
    """Discord API는 명시 User-Agent를 요구한다. urllib 기본값이면 403."""
    assert USER_AGENT and "urllib" not in USER_AGENT.lower(), USER_AGENT


if __name__ == "__main__":
    ok = True
    for name, fn in [
        ("embed 핵심 필드", test_embed_core_fields),
        ("footer에 프로젝트+규칙", test_embed_footer_has_project_and_rule),
        ("태그 필드", test_embed_tag_fields),
        ("레벨별 색상 매핑", test_embed_level_color_mapping),
        ("제목 없으면 metadata 폴백", test_embed_missing_title_falls_back_to_metadata),
        ("issue 리소스 형태", test_embed_issue_resource_shape),
        ("실제 issue: footer가 프로젝트명", test_real_issue_footer_is_project_name_not_dict),
        ("실제 issue: 전체 embed", test_real_issue_full_embed),
        ("dict 태그 처리", test_embed_dict_tags),
        ("올바른 서명 통과", test_signature_valid),
        ("틀린 서명 거부", test_signature_wrong_rejected),
        ("서명 없음 거부", test_signature_missing_rejected),
        ("시크릿 미설정 거부", test_signature_empty_secret_rejected),
        ("비ASCII 서명 거부", test_signature_non_ascii_rejected),
        ("User-Agent 설정됨", test_user_agent_is_set),
        ("issue는 생성과 해결만 처리", test_relay_issue_created_and_resolved),
        ("UptimeRobot 중단 카드", test_uptime_down_card),
        ("UptimeRobot 복구 카드와 중단 시간", test_uptime_up_card_duration),
        ("UptimeRobot embed 형식과 모르는 형식", test_uptime_embed_shape_and_unknown),
        ("UptimeRobot 경로 토큰 검사", test_uptime_endpoint_token),
        ("내부 알림 카드", test_notify_endpoint),
        ("채널별 웹훅과 기본값", test_routes_fall_back),
        ("내부 알림 key로 카드 수정", test_notify_key_settles_card),
        ("UptimeRobot 복구가 중단 카드를 수정", test_uptime_up_edits_down_card),
        ("Sentry 해결이 카드를 수정", test_sentry_resolved_edits_card),
        ("보낸 카드 기록", test_sent_log_records_send_and_edit),
        ("UptimeRobot 빈 본문은 경고 아님", test_uptime_empty_body_not_warning),
        ("Sentry 무음 규칙과 이슈 키", test_sentry_quiet_rules),
        ("Sentry 새 이슈 카드", test_sentry_issue_card),
        ("Sentry 재발 카드", test_sentry_regression_card),
        ("Sentry warning과 모르는 형식", test_sentry_warning_and_unknown),
        ("긴 제목 자르기", test_long_title_clipped),
        ("로그에서 경로 토큰 가림", test_secret_path_redacted),
    ]:
        ok = run(name, fn) and ok
    sys.exit(0 if ok else 1)
